"""Rendimento do FUNDEB por saldo consolidado (plano FUNDEB_Conciliacao).

Fórmula entre dois extratos consecutivos:

  RF = SF − SI − R + D

em que SF/SI = conta corrente + BB RF SD + BB RF CP (sem duplicar
Invest. Resgate Autom. nem o saldo informado do BB), R = receitas
e D = despesas do livro na data do fluxo.

Se o PDF da manhã ainda não refletiu receita/despesa do fluxo,
o consolidado econômico de fim de dia ajusta:

  SF_econ = SF_extrato − D_não_refletida + R_não_refletida

R e D permanecem na data do fluxo (não são empurrados para outro dia).
Rendimento negativo residual não é lançado como receita.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from .finance import clean_text, parse_number
from .repository import connect

FUNDO_SD = "BB RF SD Diferenciado"
FUNDO_CP = "BB RF CP Automatico"

# Mantidos para análises auxiliares / compatibilidade.
TAXA_MAX_DIA = 0.0015
TAXA_REF_DIA_PADRAO = 0.0005

RE_SALDO_FECHAMENTO = re.compile(
    r"^(\d{2}/\d{2}/\d{4}).*00000999.*S\s*A\s*L\s*D\s*O.*?([\d.]+,\d{2})\s*([CD])?",
    re.IGNORECASE,
)
RE_INVEST_AUTO = re.compile(
    r"Invest\.?\s*Resgate\s*Autom\.?\s*([\d.]+,\d{2})",
    re.IGNORECASE,
)
RE_SALDO_TOTAL = re.compile(
    r"^Saldo\s+([\d.]+,\d{2})",
    re.IGNORECASE,
)
# Conta corrente quando não há linha 00000999 (ex.: "SaldoAtual 1.061.858,80 C").
RE_SALDO_ATUAL = re.compile(
    r"Saldo\s*Atual\s+([\d.]+,\d{2})\s*([CD])?",
    re.IGNORECASE,
)
RE_CABECALHO_FUNDOS = re.compile(
    r"Saldo\s*de\s*fundos\s*de\s*investimento",
    re.IGNORECASE,
)
RE_FUNDO = re.compile(
    r"^(BB\s*RF\s*.+?)\s+([\d.]+,\d{2})\s*[CD]?\s*$",
    re.IGNORECASE,
)


def _parse_data_br(texto: str) -> Optional[date]:
    try:
        return datetime.strptime(texto, "%d/%m/%Y").date()
    except ValueError:
        return None


def normalizar_nome_fundo(nome: str) -> str:
    bruto = re.sub(r"\s+", " ", str(nome or "")).strip().upper()
    bruto = bruto.replace(".", "")
    colado = re.sub(r"\s+", "", bruto)
    if "CP" in colado and "AUTOM" in colado:
        return FUNDO_CP
    if "SD" in colado and "DIFERENC" in colado:
        return FUNDO_SD
    return re.sub(r"\s+", " ", str(nome or "")).strip() or "FUNDO"


def extrair_snapshot_extrato(linhas: list[str]) -> Optional[dict]:
    """Lê o rodapé do extrato: CC, resgate automático e fundos."""
    if not linhas:
        return None

    data_ref: Optional[date] = None
    saldo_cc = None
    cc_lido = False
    saldo_atual = None
    invest_auto = None
    saldo_total = None
    fundos: dict[str, float] = {}
    lendo_fundos = False

    for linha in linhas:
        texto = str(linha or "").strip()
        if not texto:
            continue

        fecha = RE_SALDO_FECHAMENTO.search(texto)
        if fecha:
            data_ref = _parse_data_br(fecha.group(1))
            saldo_cc = parse_number(fecha.group(2))
            # No extrato BB, "D" = saldo devedor (negativo).
            if (fecha.group(3) or "").upper() == "D":
                saldo_cc = -abs(float(saldo_cc or 0.0))
            cc_lido = True
            lendo_fundos = False
            continue

        atual = RE_SALDO_ATUAL.search(texto)
        if atual and not cc_lido:
            saldo_atual = parse_number(atual.group(1))
            if (atual.group(2) or "").upper() == "D":
                saldo_atual = -abs(float(saldo_atual or 0.0))
            continue

        invest = RE_INVEST_AUTO.search(texto)
        if invest:
            invest_auto = parse_number(invest.group(1))
            continue

        if RE_CABECALHO_FUNDOS.search(texto):
            lendo_fundos = True
            continue

        if lendo_fundos:
            if texto.startswith("---") or texto.startswith("***") or texto.upper().startswith("OBS"):
                lendo_fundos = False
                continue
            if texto.lower().startswith("transacao") or texto.lower().startswith("transação"):
                lendo_fundos = False
                continue
            fundo = RE_FUNDO.match(texto)
            if fundo:
                nome = normalizar_nome_fundo(fundo.group(1))
                fundos[nome] = parse_number(fundo.group(2))
                continue
            # OCR cola o nome (BBRFSDDiferenciad 22.170.073,50)
            dinheiro = re.search(r"([\d.]+,\d{2})\s*[CD]?\s*$", texto)
            if dinheiro and re.search(r"BB\s*RF|BBRF", texto, re.IGNORECASE):
                nome = normalizar_nome_fundo(re.sub(r"[\d.,\sCD]+$", "", texto))
                fundos[nome] = parse_number(dinheiro.group(1))
            continue

        if invest_auto is not None and saldo_total is None:
            total = RE_SALDO_TOTAL.match(texto)
            if total:
                saldo_total = parse_number(total.group(1))

    if data_ref is None and invest_auto is None and not fundos:
        return None

    fundos_norm = {
        normalizar_nome_fundo(nome): float(valor or 0.0)
        for nome, valor in fundos.items()
    }
    aplicado = round(
        float(fundos_norm.get(FUNDO_SD) or 0.0)
        + float(fundos_norm.get(FUNDO_CP) or 0.0),
        2,
    )
    if aplicado <= 0.009:
        aplicado = round(float(invest_auto or 0.0), 2)

    # Sem linha 00000999: recupera CC.
    # 1) SaldoAtual (crédito parado na conta antes do sweep).
    # 2) Saldo BB − Invest. Resgate Autom. (layout típico do BB).
    # 3) Saldo BB − (SD+CP) só quando o Saldo cobre os fundos (caso 01/12).
    if not cc_lido:
        if saldo_atual is not None and abs(float(saldo_atual)) > 0.009:
            saldo_cc = float(saldo_atual)
        elif saldo_total is not None and float(invest_auto or 0.0) > 0.009:
            derivado_auto = round(float(saldo_total) - float(invest_auto or 0.0), 2)
            if abs(derivado_auto) > 0.009:
                saldo_cc = derivado_auto
            else:
                saldo_cc = 0.0
        elif saldo_total is not None:
            derivado = round(float(saldo_total) - aplicado, 2)
            if derivado > 0.009:
                saldo_cc = derivado

    if saldo_total is None:
        saldo_total = float(saldo_cc or 0.0) + float(invest_auto or 0.0)

    return {
        "data": data_ref,
        "saldo_cc": float(saldo_cc or 0.0),
        "invest_resgate_auto": float(invest_auto or 0.0),
        "saldo_total": float(saldo_total or 0.0),
        "fundos": fundos,
    }


def inferir_data_arquivo(
    nome: str,
    *,
    ano_ref: Optional[int] = None,
) -> Optional[date]:
    """Tenta achar a data do extrato no nome do arquivo.

    Exemplos: fundeb - 25.11.pdf, fundeb 25.10.pdf, 20261025_....
    Ignora o prefixo de upload YYYYMMDD_HHMMSS_ (senão todos viram o dia do upload).
    """
    base = Path(str(nome or "")).name
    # 20261202_101559_fundeb - 25.11.pdf → fundeb - 25.11.pdf
    sem_prefixo = re.sub(r"^\d{8}_\d{6}_", "", base)
    ano = int(ano_ref or date.today().year)

    m = re.search(r"(\d{2})[./-](\d{2})[./-](20\d{2})", sem_prefixo)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            pass

    # Preferir dia.mês do nome humano (25.11) antes de qualquer YYYYMMDD.
    m = re.search(r"(?<!\d)(\d{1,2})[./-](\d{1,2})(?!\d)", sem_prefixo)
    if m:
        try:
            return date(ano, int(m.group(2)), int(m.group(1)))
        except ValueError:
            pass

    m = re.search(r"(20\d{2})[._-]?(\d{2})[._-]?(\d{2})", sem_prefixo)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    return None


def completar_data_snapshot(
    snapshot: Optional[dict],
    dias: list[date],
    *,
    nome_arquivo: str = "",
) -> Optional[dict]:
    """Garante data no snapshot para gravar na aba Rendimentos.

    Prioridade: data do rodapé → data no nome do arquivo → datas de movimento.
    Em dia sem lançamento o PDF costuma só trazer data do dia anterior nas
    linhas; o nome (ex.: fundeb - 25.11.pdf) é a âncora correta.
    """
    if not snapshot:
        return None

    data_ref = snapshot.get("data")
    if isinstance(data_ref, str) and data_ref:
        try:
            data_ref = date.fromisoformat(data_ref[:10])
        except ValueError:
            data_ref = None
    elif not isinstance(data_ref, date):
        data_ref = None

    dias_ok = sorted({d for d in (dias or []) if isinstance(d, date)})
    ano_ref = dias_ok[-1].year if dias_ok else None
    data_nome = inferir_data_arquivo(nome_arquivo, ano_ref=ano_ref) if nome_arquivo else None

    if data_ref is None and data_nome is not None:
        data_ref = data_nome
    elif data_ref is None and dias_ok:
        data_ref = dias_ok[0] if len(dias_ok) == 1 else max(dias_ok)

    if data_ref is None:
        return snapshot

    saida = dict(snapshot)
    saida["data"] = data_ref
    return saida


def saldo_resgate_automatico(snapshot: dict) -> float:
    """Saldo da linha Invest. Resgate Autom. (fallback: BB RF SD)."""
    if not snapshot:
        return 0.0
    auto = float(snapshot.get("invest_resgate_auto") or 0.0)
    if auto > 0.009:
        return round(auto, 2)
    for nome, valor in (snapshot.get("fundos") or {}).items():
        if normalizar_nome_fundo(nome) == FUNDO_SD:
            return round(float(valor or 0.0), 2)
    return 0.0


def componentes_consolidado(snapshot: dict) -> dict:
    """CC + SD + CP sem duplicar Invest. Resgate Autom. / Saldo BB.

    Prioriza o quadro de fundos. Se só houver a linha Invest. Resgate Autom.,
    usa-a como SD quando CP não estiver listado; se CP existir e o auto for
    aproximadamente SD+CP, deriva SD = auto − CP.
    """
    if not snapshot:
        return {
            "saldo_cc": 0.0,
            "fundo_sd": 0.0,
            "fundo_cp": 0.0,
            "consolidado": 0.0,
        }

    cc = round(float(snapshot.get("saldo_cc") or 0.0), 2)
    fundos: dict[str, float] = {}
    for nome, valor in (snapshot.get("fundos") or {}).items():
        fundos[normalizar_nome_fundo(nome)] = round(float(valor or 0.0), 2)

    sd = float(fundos.get(FUNDO_SD) or 0.0)
    cp = float(fundos.get(FUNDO_CP) or 0.0)
    auto = round(float(snapshot.get("invest_resgate_auto") or 0.0), 2)

    if sd <= 0.009 and auto > 0.009:
        if cp > 0.009 and auto + 0.02 >= cp:
            derivado = round(auto - cp, 2)
            # Auto parece SD+CP (caso 02/12); senão auto é só o SD.
            if abs(auto - (derivado + cp)) <= 0.02 and derivado > 0.009:
                sd = derivado
            else:
                sd = auto
        else:
            sd = auto

    consolidado = round(cc + sd + cp, 2)
    return {
        "saldo_cc": cc,
        "fundo_sd": round(sd, 2),
        "fundo_cp": round(cp, 2),
        "consolidado": consolidado,
    }


def saldo_consolidado(snapshot: dict) -> float:
    """Patrimônio na emissão: conta corrente + SD + CP."""
    return float(componentes_consolidado(snapshot)["consolidado"])


def patrimonio_fundos(snapshot: dict) -> float:
    """SD + CP (sem CC), sem duplicar Invest. Resgate Autom."""
    comp = componentes_consolidado(snapshot)
    return round(float(comp["fundo_sd"]) + float(comp["fundo_cp"]), 2)


def patrimonio(snapshot: dict) -> float:
    """CC + SD + CP (saldo consolidado da planilha)."""
    return saldo_consolidado(snapshot)


RE_TRANSFERENCIA_FUNDO = re.compile(
    r"\b(resgate|aplica[cç][aã]o|aplicacao)\b|"
    r"resgate\s+fundo|fundo\s+para\s+cobrir|"
    r"aplica[cç][aã]o\s+em\s+fundo|aplicacao\s+em\s+fundo",
    re.IGNORECASE,
)
RE_RESGATE = re.compile(r"resgate|fundo\s+para\s+cobrir", re.IGNORECASE)
RE_APLICACAO = re.compile(r"aplica[cç][aã]o|aplicacao", re.IGNORECASE)


def _as_date(valor) -> Optional[date]:
    if isinstance(valor, date):
        return valor
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, str) and valor:
        try:
            return date.fromisoformat(valor[:10])
        except ValueError:
            return None
    return None


def movimento_entra_no_rendimento(mov: dict) -> bool:
    """True se o lançamento é crédito/despesa operacional da conferência."""
    if mov.get("ajuste_saldo"):
        return False

    categoria = clean_text(mov.get("categoria")).upper()
    descricao = clean_text(mov.get("descricao"))
    valor = float(mov.get("realizada") or 0.0)

    if categoria == "RENDIMENTOS":
        return False
    if abs(valor) < 0.005:
        return False
    # OUTROS (resgate, Editável, ajuste manual) não entra na conferência.
    if categoria == "OUTROS":
        return False
    if RE_TRANSFERENCIA_FUNDO.search(descricao):
        return False
    # Crédito negativo distorce a fórmula (vira “rendimento” artificial).
    if mov.get("tipo") == "receita" and valor < 0:
        return False
    return True


def totais_operacionais(inicio: date, fim: date) -> dict:
    """Créditos e despesas operacionais do intervalo (sem transferência/ajuste)."""
    from . import repository

    if inicio > fim:
        return {"creditos": 0.0, "despesas": 0.0, "ignorados": 0}

    creditos = 0.0
    despesas = 0.0
    ignorados = 0
    for mov in repository.fetch_movimentos(inicio, fim):
        if not movimento_entra_no_rendimento(mov):
            if float(mov.get("realizada") or 0.0):
                ignorados += 1
            continue
        valor = float(mov.get("realizada") or 0.0)
        if mov.get("tipo") == "receita":
            creditos += valor
        elif mov.get("tipo") == "despesa":
            despesas += valor
    return {
        "creditos": round(creditos, 2),
        "despesas": round(despesas, 2),
        "ignorados": ignorados,
    }


def _classificar_transferencia(mov: dict) -> Optional[str]:
    """Retorna 'resgate', 'aplicacao' ou None."""
    if mov.get("ajuste_saldo"):
        return None
    valor = abs(float(mov.get("realizada") or 0.0))
    if valor < 0.005:
        return None
    descricao = clean_text(mov.get("descricao"))
    categoria = clean_text(mov.get("categoria")).upper()
    texto = f"{categoria} {descricao}"
    # Resgate tem prioridade se os dois termos aparecerem.
    if RE_RESGATE.search(texto):
        return "resgate"
    if RE_APLICACAO.search(texto):
        return "aplicacao"
    return None


def totais_transferencia_fundo(inicio: date, fim: date) -> dict:
    """Soma resgates e aplicações lançados no intervalo (livro)."""
    from . import repository

    if inicio > fim:
        return {"resgates": 0.0, "aplicacoes": 0.0, "qtd": 0}

    resgates = 0.0
    aplicacoes = 0.0
    qtd = 0
    for mov in repository.fetch_movimentos(inicio, fim):
        tipo = _classificar_transferencia(mov)
        if not tipo:
            continue
        valor = abs(float(mov.get("realizada") or 0.0))
        qtd += 1
        if tipo == "resgate":
            resgates += valor
        else:
            aplicacoes += valor
    return {
        "resgates": round(resgates, 2),
        "aplicacoes": round(aplicacoes, 2),
        "qtd": qtd,
    }


def _saldos_fundos_snapshot(snapshot: dict) -> dict[str, float]:
    """Saldos por fundo sem duplicar SD quando já há Invest. Resgate Automático."""
    fundos = dict(snapshot.get("fundos") or {})
    auto = float(snapshot.get("invest_resgate_auto") or 0.0)
    saida: dict[str, float] = {}
    if auto > 0.009:
        saida[FUNDO_SD] = auto
        for nome, valor in fundos.items():
            if normalizar_nome_fundo(nome) == FUNDO_SD:
                continue
            saida[normalizar_nome_fundo(nome)] = float(valor or 0.0)
    else:
        for nome, valor in fundos.items():
            saida[normalizar_nome_fundo(nome)] = float(valor or 0.0)
    return saida


def _taxa_dia(antes: float, variacao: float, dias: int) -> Optional[float]:
    if antes <= 0.009 or dias <= 0:
        return None
    return variacao / antes / dias


def _analise_por_fundo(
    anterior: dict,
    atual: dict,
    *,
    dias: int,
) -> tuple[list[dict], float, float, Optional[float]]:
    """Separa overnight de aporte/resgate por fundo e devolve taxa de referência."""
    ant = _saldos_fundos_snapshot(anterior)
    atu = _saldos_fundos_snapshot(atual)
    dias = max(int(dias or 1), 1)

    # Taxa do CP como referência (fundo que quase não recebe sweep de imposto).
    taxa_ref = None
    cp_ant = float(ant.get(FUNDO_CP) or 0.0)
    cp_atu = float(atu.get(FUNDO_CP) or 0.0)
    if cp_ant > 0.009:
        taxa_cp = _taxa_dia(cp_ant, cp_atu - cp_ant, dias)
        if taxa_cp is not None and abs(taxa_cp) <= TAXA_MAX_DIA:
            taxa_ref = taxa_cp
    if taxa_ref is None:
        taxa_ref = TAXA_REF_DIA_PADRAO

    por_fundo = []
    rendimento = 0.0
    aplicacoes_liq = 0.0
    for nome in sorted(set(ant) | set(atu)):
        antes = float(ant.get(nome) or 0.0)
        depois = float(atu.get(nome) or 0.0)
        variacao = round(depois - antes, 2)
        taxa = _taxa_dia(antes, variacao, dias)
        alerta = bool(taxa is not None and abs(taxa) > TAXA_MAX_DIA)

        if antes <= 0.009:
            # Saldo novo / zerado: variação é aporte ou resgate, não overnight.
            rend_f = 0.0
            aplic_f = variacao
            alerta = abs(variacao) > 0.009
        elif taxa is not None and abs(taxa) > TAXA_MAX_DIA:
            alerta = True
            if variacao < 0:
                # Queda forte: principal saiu (resgate). Overnight só no que ficou,
                # pela taxa de referência e pelo menor saldo do intervalo.
                base = min(antes, depois)
                rend_f = round(base * taxa_ref * dias, 2) if base > 0.009 else 0.0
                aplic_f = round(variacao - rend_f, 2)
            else:
                # Alta forte: principal entrou (aplicação). Overnight pela taxa ref.
                rend_f = round(antes * taxa_ref * dias, 2)
                aplic_f = round(variacao - rend_f, 2)
        else:
            rend_f = variacao
            aplic_f = 0.0

        rendimento += rend_f
        aplicacoes_liq += aplic_f
        por_fundo.append(
            {
                "fundo": nome,
                "anterior": round(antes, 2),
                "atual": round(depois, 2),
                "variacao": variacao,
                "taxa_dia": None if taxa is None else round(taxa * 100, 4),
                "taxa_periodo": None
                if antes <= 0.009
                else round((variacao / antes) * 100, 4),
                "rendimento": round(rend_f, 2),
                "aplicacao": round(aplic_f, 2),
                "alerta": alerta,
            }
        )

    return por_fundo, round(rendimento, 2), round(aplicacoes_liq, 2), taxa_ref


def _distancia_saldo(si: float, sf: float, r: float, d: float) -> float:
    """Quão perto SF está de SI + R − D (antes do rendimento)."""
    return abs(round(sf - (si + r - d), 2))


def escolher_despesas_refletidas(
    si: float,
    sf: float,
    creditos: float,
    *,
    despesas_novas: float = 0.0,
    despesas_carregadas: float = 0.0,
) -> dict:
    """Escolhe qual fatia de D já está no saldo do extrato (legado / testes)."""
    r = round(float(creditos or 0.0), 2)
    novas = round(max(float(despesas_novas or 0.0), 0.0), 2)
    carregadas = round(max(float(despesas_carregadas or 0.0), 0.0), 2)
    total = round(carregadas + novas, 2)
    fluxo = escolher_fluxos_refletidos(si, sf, r, total)
    return {
        "despesas_usadas": float(fluxo["despesas_usadas"]),
        "despesas_pendentes": float(fluxo["despesas_nao_refletidas"]),
        "despesas_novas": novas,
        "despesas_carregadas": carregadas,
        "distancia": float(fluxo["distancia"]),
    }


def escolher_fluxos_refletidos(
    si: float,
    sf: float,
    creditos: float,
    despesas: float,
) -> dict:
    """Escolhe quanto de R e D já está no extrato.

    Testa combinações 0/total de receita e despesa e fica com a que
    minimiza |SF − (SI + R − D)|.
    """
    r = round(max(float(creditos or 0.0), 0.0), 2)
    d = round(max(float(despesas or 0.0), 0.0), 2)
    melhor_r = 0.0
    melhor_d = 0.0
    melhor_dist = _distancia_saldo(si, sf, 0.0, 0.0)
    for rr in sorted({0.0, r}):
        for dd in sorted({0.0, d}):
            dist = _distancia_saldo(si, sf, rr, dd)
            if dist < melhor_dist - 0.005:
                melhor_dist = dist
                melhor_r = rr
                melhor_d = dd
    return {
        "receitas_usadas": round(melhor_r, 2),
        "despesas_usadas": round(melhor_d, 2),
        "receitas_nao_refletidas": round(max(r - melhor_r, 0.0), 2),
        "despesas_nao_refletidas": round(max(d - melhor_d, 0.0), 2),
        "distancia": round(melhor_dist, 2),
    }


def calcular_rendimento(
    anterior: dict,
    atual: dict,
    *,
    creditos: float = 0.0,
    despesas: float = 0.0,
    saldo_anterior_economico: Optional[float] = None,
    despesas_carregadas: float = 0.0,
) -> dict:
    """RF = SF − SI − R + D no saldo consolidado (CC + SD + CP).

    R e D ficam na data do fluxo. O SF econômico incorpora o que o PDF
    ainda não refletiu: SF − D_não_refletida + R_não_refletida.
    """
    del despesas_carregadas  # legado do carry; não desloca mais despesa

    data_ant = _as_date(anterior.get("data"))
    data_atu = _as_date(atual.get("data"))

    comp_ant = componentes_consolidado(anterior)
    comp_atu = componentes_consolidado(atual)
    si_bruto = float(comp_ant["consolidado"])
    sf_bruto = float(comp_atu["consolidado"])
    si = (
        round(float(saldo_anterior_economico), 2)
        if saldo_anterior_economico is not None
        else si_bruto
    )
    r = round(max(float(creditos or 0.0), 0.0), 2)
    d = round(max(float(despesas or 0.0), 0.0), 2)

    fluxo = escolher_fluxos_refletidos(si, sf_bruto, r, d)
    r_nao = float(fluxo["receitas_nao_refletidas"])
    d_nao = float(fluxo["despesas_nao_refletidas"])
    # Se o crédito já está estacionado na CC do extrato, não soma de novo
    # no saldo econômico (senão vira rendimento fantasma no dia do sweep).
    cc_atual = float(comp_atu["saldo_cc"])
    if r_nao > 0.009 and cc_atual + 0.02 >= r_nao:
        r_nao = 0.0
    sf = round(sf_bruto - d_nao + r_nao, 2)
    residuo = round(sf - si - r + d, 2)
    variacao = round(sf - si, 2)
    intervalo = (
        (data_atu - data_ant).days
        if isinstance(data_ant, date) and isinstance(data_atu, date)
        else 1
    ) or 1

    # Overnight típico << 0,15%/dia; resíduo absurdo = conciliação incompleta.
    limite_residuo = max(abs(si) * TAXA_MAX_DIA * intervalo * 5.0, 200_000.0)
    residuo_fora_faixa = abs(residuo) > limite_residuo + 0.009
    # Imposto/crédito sem eco no extrato não vira rendimento negativo lançável.
    rendimento_negativo = residuo < -0.009
    pendente = residuo_fora_faixa or rendimento_negativo
    avisos: list[str] = []
    if d_nao > 0.009 or r_nao > 0.009:
        partes = [f"extrato R$ {sf_bruto:,.2f}"]
        if d_nao > 0.009:
            partes.append(f"− despesa ainda não no PDF (R$ {d_nao:,.2f})")
        if r_nao > 0.009:
            partes.append(f"+ receita ainda não no PDF (R$ {r_nao:,.2f})")
        avisos.append(
            ("Saldo econômico: " + " ".join(partes) + ".")
            .replace(",", "X")
            .replace(".", ",")
            .replace("X", ".")
        )
    if rendimento_negativo and not residuo_fora_faixa:
        situacao = "pendente"
        rendimento = None
        avisos.append(
            "Resíduo negativo — receita do livro maior que a variação do extrato; "
            "não lança rendimento."
        )
    elif residuo_fora_faixa:
        situacao = "pendente"
        rendimento = None
        avisos.append(
            "Resíduo fora da faixa esperada de rendimento — "
            "confira receitas/despesas e o horário do extrato."
        )
    else:
        situacao = "rendimento"
        rendimento = residuo

    motivo = " ".join(avisos) if avisos else None

    taxa_bruta = _taxa_dia(si, residuo if rendimento is not None else variacao, intervalo)
    taxa_rend = (
        None
        if rendimento is None or si <= 0.009
        else round((float(rendimento) / si / intervalo) * 100, 4)
    )

    por_fundo, _, _, taxa_ref = _analise_por_fundo(anterior, atual, dias=intervalo)
    por_fundo.insert(
        0,
        {
            "fundo": "Saldo consolidado (CC+SD+CP)",
            "anterior": si,
            "atual": sf,
            "variacao": variacao,
            "taxa_dia": None if taxa_bruta is None else round(taxa_bruta * 100, 4),
            "taxa_periodo": None if si <= 0.009 else round((variacao / si) * 100, 4),
            "rendimento": 0.0 if rendimento is None else float(rendimento),
            "aplicacao": 0.0,
            "alerta": pendente,
        },
    )

    return {
        "data_anterior": data_ant,
        "data_atual": data_atu,
        "saldo_anterior": si,
        "creditos": r,
        "despesas": d,
        "despesas_novas": d,
        "despesas_carregadas": 0.0,
        "despesas_pendentes": 0.0,
        "despesas_nao_refletidas": d_nao,
        "receitas_nao_refletidas": r_nao,
        "ajuste_despesa": d_nao,
        "ajuste_receita": r_nao,
        "consolidado_extrato_anterior": si_bruto,
        "consolidado_extrato_atual": sf_bruto,
        "saldo_esperado": round(si + r - d, 2),
        "saldo_final": sf,
        "variacao_fundos": variacao,
        "residuo": residuo,
        "resgates": 0.0,
        "aplicacoes": 0.0,
        "aplicacoes_livro": 0.0,
        "rendimento_total": rendimento,
        "usado_pagamento": False,
        "pendente": pendente,
        "situacao_rendimento": situacao,
        "motivo": motivo,
        "taxa_dia": None if taxa_bruta is None else round(taxa_bruta * 100, 4),
        "taxa_dia_ref": round(float(taxa_ref or TAXA_REF_DIA_PADRAO) * 100, 4),
        "taxa_dia_rendimento": taxa_rend,
        "alerta_taxa": pendente,
        "por_fundo": por_fundo,
        "saldo_cc_anterior": float(comp_ant["saldo_cc"]),
        "saldo_cc_atual": float(comp_atu["saldo_cc"]),
        "fundo_sd_anterior": float(comp_ant["fundo_sd"]),
        "fundo_sd_atual": float(comp_atu["fundo_sd"]),
        "fundo_cp_anterior": float(comp_ant["fundo_cp"]),
        "fundo_cp_atual": float(comp_atu["fundo_cp"]),
        "invest_resgate_auto_anterior": saldo_resgate_automatico(anterior),
        "invest_resgate_auto_atual": saldo_resgate_automatico(atual),
        "componentes_anterior": comp_ant,
        "componentes_atual": comp_atu,
        "fonte_saldo": "consolidado",
    }


def init_saldos_extrato() -> None:
    with connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS saldos_extrato (
                data DATE PRIMARY KEY,
                saldo_cc REAL NOT NULL DEFAULT 0,
                invest_resgate_auto REAL NOT NULL DEFAULT 0,
                saldo_total REAL NOT NULL DEFAULT 0,
                fundos_json TEXT NOT NULL DEFAULT '{}',
                origem TEXT,
                atualizado_em TIMESTAMP NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS extratos_arquivos (
                nome TEXT PRIMARY KEY,
                tamanho INTEGER NOT NULL,
                mtime REAL NOT NULL,
                data_saldo DATE,
                ok INTEGER NOT NULL DEFAULT 1,
                motivo TEXT,
                processado_em TIMESTAMP NOT NULL
            )
            """
        )


def _row_to_snapshot(row) -> dict:
    try:
        fundos = json.loads(row["fundos_json"] or "{}")
    except json.JSONDecodeError:
        fundos = {}
    data_ref = row["data"]
    if isinstance(data_ref, str):
        data_ref = date.fromisoformat(data_ref[:10])
    keys = row.keys() if hasattr(row, "keys") else []
    return {
        "data": data_ref,
        "saldo_cc": float(row["saldo_cc"] or 0),
        "invest_resgate_auto": float(row["invest_resgate_auto"] or 0),
        "saldo_total": float(row["saldo_total"] or 0),
        "fundos": fundos,
        "origem": row["origem"] if "origem" in keys else None,
        "atualizado_em": row["atualizado_em"] if "atualizado_em" in keys else None,
    }


def salvar_snapshot(snapshot: dict, origem: str = "") -> dict:
    init_saldos_extrato()
    data_ref = snapshot.get("data")
    if not data_ref:
        raise ValueError("Snapshot de extrato sem data de saldo.")
    if isinstance(data_ref, str):
        data_ref = date.fromisoformat(data_ref[:10])

    with connect() as conn:
        conn.execute(
            """
            INSERT INTO saldos_extrato (
                data, saldo_cc, invest_resgate_auto, saldo_total,
                fundos_json, origem, atualizado_em
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(data) DO UPDATE SET
                saldo_cc = excluded.saldo_cc,
                invest_resgate_auto = excluded.invest_resgate_auto,
                saldo_total = excluded.saldo_total,
                fundos_json = excluded.fundos_json,
                origem = excluded.origem,
                atualizado_em = excluded.atualizado_em
            """,
            (
                data_ref.isoformat(),
                float(snapshot.get("saldo_cc") or 0),
                float(snapshot.get("invest_resgate_auto") or 0),
                float(snapshot.get("saldo_total") or 0),
                json.dumps(snapshot.get("fundos") or {}, ensure_ascii=False),
                origem or None,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
    salvo = dict(snapshot)
    salvo["data"] = data_ref
    salvo["origem"] = origem
    return salvo


def obter_snapshot(dia: date) -> Optional[dict]:
    init_saldos_extrato()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT data, saldo_cc, invest_resgate_auto, saldo_total, fundos_json, origem
            FROM saldos_extrato WHERE data = ?
            """,
            (dia.isoformat(),),
        ).fetchone()
    return _row_to_snapshot(row) if row else None


def snapshot_anterior(dia: date) -> Optional[dict]:
    init_saldos_extrato()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT data, saldo_cc, invest_resgate_auto, saldo_total, fundos_json, origem
            FROM saldos_extrato
            WHERE data < ?
            ORDER BY data DESC
            LIMIT 1
            """,
            (dia.isoformat(),),
        ).fetchone()
    return _row_to_snapshot(row) if row else None


def listar_snapshots() -> list[dict]:
    """Todos os rodapés de extrato gravados, do mais antigo ao mais novo."""
    init_saldos_extrato()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT data, saldo_cc, invest_resgate_auto, saldo_total,
                   fundos_json, origem, atualizado_em
            FROM saldos_extrato
            ORDER BY data ASC
            """
        ).fetchall()
    return [_row_to_snapshot(row) for row in rows]


def serie_rendimentos() -> dict:
    """Série entre extratos pelo saldo consolidado (CC + SD + CP)."""
    snaps = listar_snapshots()
    linhas = []
    total_conferido = 0.0
    dias_conferidos = 0
    intervalos_pendentes = 0
    movimentos_ignorados = 0
    saldo_economico_anterior: Optional[float] = None

    for indice, atual in enumerate(snaps):
        data_atu = _as_date(atual.get("data"))
        comp = componentes_consolidado(atual)
        consolidado = float(comp["consolidado"])
        item = {
            "data": data_atu.isoformat() if data_atu else atual.get("data"),
            "saldo_cc": comp["saldo_cc"],
            "fundo_sd": comp["fundo_sd"],
            "fundo_cp": comp["fundo_cp"],
            "invest_resgate_auto": saldo_resgate_automatico(atual),
            "saldo_total": atual.get("saldo_total"),
            "patrimonio": consolidado,
            "consolidado": consolidado,
            "fundos": dict(atual.get("fundos") or {}),
            "origem": atual.get("origem") or "",
            "atualizado_em": atual.get("atualizado_em") or "",
            "conferido": False,
            "data_anterior": None,
            "intervalo_dias": None,
            "saldo_anterior": None,
            "creditos": None,
            "despesas": None,
            "despesas_pendentes": None,
            "ajuste_despesa": None,
            "saldo_esperado": None,
            "saldo_final": consolidado,
            "variacao_fundos": None,
            "residuo": None,
            "resgates": None,
            "aplicacoes": None,
            "rendimento_total": None,
            "rendimento_diario": None,
            "usado_pagamento": False,
            "pendente": False,
            "situacao_rendimento": "base" if indice == 0 else None,
            "taxa_dia": None,
            "taxa_dia_ref": None,
            "taxa_dia_rendimento": None,
            "alerta_taxa": False,
            "por_fundo": [],
            "motivo": None,
            "fonte_saldo": "consolidado",
            "movimentos_ignorados": 0,
        }

        if indice == 0 or data_atu is None:
            item["motivo"] = (
                "Ponto de partida — o rendimento sai a partir do próximo extrato "
                "(saldo consolidado CC + SD + CP)."
            )
            item["por_fundo"] = [
                {
                    "fundo": "Saldo consolidado (CC+SD+CP)",
                    "anterior": consolidado,
                    "atual": consolidado,
                    "variacao": 0.0,
                    "taxa_dia": None,
                    "rendimento": 0.0,
                    "aplicacao": 0.0,
                    "alerta": False,
                }
            ]
            saldo_economico_anterior = consolidado
            linhas.append(item)
            continue

        anterior = snaps[indice - 1]
        data_ant = _as_date(anterior.get("data"))
        # Intervalo (emissão anterior, emissão atual]: movimentos no dia atual
        # e nos dias intermediários, sem contar o dia-base anterior.
        inicio_mov = data_ant + timedelta(days=1) if data_ant else data_atu
        totais = totais_operacionais(inicio_mov, data_atu)
        movimentos_ignorados += int(totais.get("ignorados") or 0)

        calculo = calcular_rendimento(
            anterior,
            atual,
            creditos=float(totais.get("creditos") or 0.0),
            despesas=float(totais.get("despesas") or 0.0),
            saldo_anterior_economico=saldo_economico_anterior,
        )
        saldo_economico_anterior = float(calculo.get("saldo_final") or consolidado)
        intervalo = (data_atu - data_ant).days if data_ant else None
        rendimento = calculo.get("rendimento_total")
        pendente = bool(calculo.get("pendente"))
        diario = None
        if rendimento is not None and intervalo and intervalo > 0:
            diario = round(float(rendimento) / intervalo, 2)

        avisos = []
        if calculo.get("motivo"):
            avisos.append(calculo["motivo"])
        if intervalo and intervalo > 1 and not pendente:
            avisos.append(
                f"Intervalo de {intervalo} dia(s): média/dia = total ÷ {intervalo}."
            )

        item.update(
            {
                "conferido": True,
                "data_anterior": calculo["data_anterior"].isoformat()
                if isinstance(calculo["data_anterior"], date)
                else calculo["data_anterior"],
                "intervalo_dias": intervalo,
                "saldo_anterior": calculo["saldo_anterior"],
                "creditos": calculo.get("creditos"),
                "despesas": calculo.get("despesas"),
                "despesas_pendentes": calculo.get("despesas_pendentes"),
                "ajuste_despesa": calculo.get("ajuste_despesa"),
                "consolidado_extrato_atual": calculo.get("consolidado_extrato_atual"),
                "saldo_esperado": calculo["saldo_esperado"],
                "saldo_final": calculo["saldo_final"],
                "consolidado": calculo["saldo_final"],
                "variacao_fundos": calculo.get("variacao_fundos"),
                "residuo": calculo.get("residuo"),
                "resgates": calculo.get("resgates"),
                "aplicacoes": calculo.get("aplicacoes"),
                "rendimento_total": rendimento,
                "rendimento_diario": diario,
                "usado_pagamento": False,
                "pendente": pendente,
                "situacao_rendimento": calculo.get("situacao_rendimento"),
                "taxa_dia": calculo.get("taxa_dia"),
                "taxa_dia_ref": calculo.get("taxa_dia_ref"),
                "taxa_dia_rendimento": calculo.get("taxa_dia_rendimento"),
                "alerta_taxa": pendente,
                "por_fundo": calculo.get("por_fundo") or [],
                "motivo": " ".join(avisos) if avisos else None,
                "movimentos_ignorados": int(totais.get("ignorados") or 0),
                "componentes_anterior": calculo.get("componentes_anterior"),
                "componentes_atual": calculo.get("componentes_atual"),
            }
        )
        dias_conferidos += 1
        if pendente:
            intervalos_pendentes += 1
        if rendimento is not None:
            total_conferido += float(rendimento)
        linhas.append(item)

    pasta = info_pasta_uploads()
    return {
        "extratos": len(snaps),
        "dias_livro": len(linhas),
        "dias_conferidos": dias_conferidos,
        "intervalos_pendentes": intervalos_pendentes,
        "rendimento_total": round(total_conferido, 2),
        "linhas": linhas,
        "pasta": pasta["pasta"],
        "arquivos_total": pasta["pdfs"],
        "pendentes": intervalos_pendentes,
        "arquivos_lidos": 0,
        "ignorados": [],
        "movimentos_ignorados": movimentos_ignorados,
        "modo": "consolidado",
    }


def _pasta_uploads() -> Path:
    from .config import get_uploads_dir

    pasta = Path(get_uploads_dir())
    pasta.mkdir(parents=True, exist_ok=True)
    return pasta


def listar_pdfs_uploads() -> list[Path]:
    pasta = _pasta_uploads()
    return sorted(
        [p for p in pasta.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"],
        key=lambda p: p.name,
    )


def _arquivo_ja_processado(arquivo: Path) -> bool:
    init_saldos_extrato()
    try:
        tamanho = arquivo.stat().st_size
        mtime = arquivo.stat().st_mtime
    except OSError:
        return False
    with connect() as conn:
        row = conn.execute(
            "SELECT tamanho, mtime FROM extratos_arquivos WHERE nome = ?",
            (arquivo.name,),
        ).fetchone()
    if not row:
        return False
    return int(row["tamanho"]) == int(tamanho) and abs(float(row["mtime"]) - float(mtime)) < 1


def _marcar_arquivo(
    arquivo: Path,
    *,
    data_saldo: Optional[date] = None,
    ok: bool = True,
    motivo: str = "",
) -> None:
    init_saldos_extrato()
    try:
        stat = arquivo.stat()
        tamanho = stat.st_size
        mtime = stat.st_mtime
    except OSError:
        return
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO extratos_arquivos (
                nome, tamanho, mtime, data_saldo, ok, motivo, processado_em
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(nome) DO UPDATE SET
                tamanho = excluded.tamanho,
                mtime = excluded.mtime,
                data_saldo = excluded.data_saldo,
                ok = excluded.ok,
                motivo = excluded.motivo,
                processado_em = excluded.processado_em
            """,
            (
                arquivo.name,
                int(tamanho),
                float(mtime),
                data_saldo.isoformat() if isinstance(data_saldo, date) else data_saldo,
                1 if ok else 0,
                motivo or None,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )


def registrar_upload(caminho: str, snapshot: Optional[dict] = None) -> None:
    """Marca o PDF gravado na importação para a aba não reprocessar à toa."""
    path = Path(caminho)
    if not path.exists():
        return
    data_ref = (snapshot or {}).get("data")
    _marcar_arquivo(path, data_saldo=data_ref, ok=bool(snapshot), motivo="" if snapshot else "sem rodapé")


def info_pasta_uploads() -> dict:
    pasta = _pasta_uploads()
    pdfs = listar_pdfs_uploads()
    return {
        "pasta": str(pasta),
        "pdfs": len(pdfs),
        "arquivos": [p.name for p in pdfs],
    }


def sincronizar_uploads(*, forcar: bool = False, limite: int = 4) -> dict:
    """Lê PDFs novos/alterados da pasta que recebe os uploads diários."""
    from . import importers

    pdfs = listar_pdfs_uploads()
    pendentes = [p for p in pdfs if forcar or not _arquivo_ja_processado(p)]
    lidos = 0
    ignorados = []
    for arquivo in pendentes[: max(1, limite) if not forcar else len(pendentes)]:
        try:
            linhas = importers.extract_lines_from_pdf(
                arquivo.read_bytes(), permitir_ocr=True
            )
            dias = importers.datas_nas_linhas(linhas)
            snapshot = completar_data_snapshot(
                extrair_snapshot_extrato(linhas),
                dias,
                nome_arquivo=arquivo.name,
            )
            saldo_ok = bool(
                snapshot
                and snapshot.get("data")
                and (
                    float(snapshot.get("invest_resgate_auto") or 0) > 0.009
                    or snapshot.get("fundos")
                )
            )
            if not saldo_ok:
                motivo = "Invest. Resgate Autom. / data não encontrados"
                ignorados.append({"arquivo": arquivo.name, "motivo": motivo})
                _marcar_arquivo(arquivo, ok=False, motivo=motivo)
                continue
            salvar_snapshot(snapshot, origem=f"uploads:{arquivo.name}")
            _marcar_arquivo(arquivo, data_saldo=snapshot["data"], ok=True)
            lidos += 1
        except Exception as exc:
            ignorados.append({"arquivo": arquivo.name, "motivo": str(exc)})

    restantes = max(0, len(pendentes) - (lidos + len(ignorados))) if not forcar else 0
    if forcar:
        restantes = 0

    serie = serie_rendimentos()
    pasta = info_pasta_uploads()
    serie["pasta"] = pasta["pasta"]
    serie["arquivos_total"] = pasta["pdfs"]
    serie["arquivos_lidos"] = lidos
    serie["pendentes"] = restantes
    serie["ignorados"] = ignorados
    return serie


def reler_uploads(
    *,
    usuario: Optional[dict] = None,
    liberados: Optional[list[str]] = None,
    sincronizar_livro: bool = True,
) -> dict:
    """Reprocessa todos os PDFs da pasta de uploads e alinha o livro."""
    serie = sincronizar_uploads(forcar=True, limite=500)
    if sincronizar_livro and usuario:
        sync = sincronizar_lancamentos_serie(
            serie,
            usuario=usuario,
            origem=f"rendimentos:{usuario.get('login') or 'sistema'}",
            liberados=list(liberados or []),
        )
        serie["sincronizacao_livro"] = sync
    return serie


def serializar_snapshot(snapshot: Optional[dict]) -> Optional[dict]:
    if not snapshot:
        return None
    data_ref = snapshot.get("data")
    return {
        "data": data_ref.isoformat() if isinstance(data_ref, date) else data_ref,
        "saldo_cc": float(snapshot.get("saldo_cc") or 0),
        "invest_resgate_auto": float(snapshot.get("invest_resgate_auto") or 0),
        "saldo_total": float(snapshot.get("saldo_total") or 0),
        "fundos": dict(snapshot.get("fundos") or {}),
    }


def serializar_calculo(calculo: dict) -> dict:
    def iso(valor):
        if isinstance(valor, date):
            return valor.isoformat()
        return valor

    saida = dict(calculo)
    saida["data_anterior"] = iso(calculo.get("data_anterior"))
    saida["data_atual"] = iso(calculo.get("data_atual"))
    return saida


def preservar_rendimentos(existentes: list[dict], novas: list[dict]) -> list[dict]:
    """Mantém RENDIMENTOS já lançados quando a importação de impostos viria zerada.

    Não preserva residual negativo (erro clássico IPVA sem eco no extrato).
    """
    from .finance import clean_text

    valor = 0.0
    for row in existentes or []:
        if clean_text(row.get("categoria")).upper() == "RENDIMENTOS":
            valor += float(row.get("realizada") or 0)
    # Negativo fantasma não deve sobreviver a reimportação de impostos.
    if abs(valor) < 0.009 or valor < -0.009:
        return novas
    for row in novas:
        if clean_text(row.get("categoria")).upper() == "RENDIMENTOS":
            if not float(row.get("realizada") or 0):
                row["realizada"] = valor
            break
    return novas


def sincronizar_lancamentos_serie(
    serie: dict,
    *,
    usuario: dict,
    origem: str,
    liberados: list[str],
) -> dict:
    """Grava/zera a linha RENDIMENTOS do livro conforme a série consolidada.

    Sem isso, 'Atualizar cálculo' só redesenha a aba e o fluxo continua com
    residual antigo (negativo / fantasma de CC omitido).
    """
    gravados = 0
    zerados = 0
    pendentes = 0
    bloqueados = 0
    detalhes: list[dict] = []

    for linha in serie.get("linhas") or []:
        if not linha.get("conferido"):
            continue
        data_ref = _as_date(linha.get("data"))
        if data_ref is None:
            continue

        rendimento = linha.get("rendimento_total")
        pendente = bool(linha.get("pendente"))
        valor_alvo: Optional[float]
        if (
            pendente
            or rendimento is None
            or float(rendimento) < -0.009
        ):
            valor_alvo = 0.0
            acao = "zerar"
        else:
            valor_alvo = round(float(rendimento), 2)
            acao = "gravar"

        # Só mexe se o livro divergir (evita histórico inútil).
        atuais = []
        try:
            from . import repository

            atuais = [
                m
                for m in repository.fetch_day(data_ref, "receita")
                if clean_text(m.get("categoria")).upper() == "RENDIMENTOS"
            ]
        except Exception:
            atuais = []
        atual_val = round(
            sum(float(m.get("realizada") or 0.0) for m in atuais),
            2,
        )
        if abs(atual_val - float(valor_alvo)) < 0.02:
            if acao == "zerar" and pendente:
                pendentes += 1
            continue

        resultado = lancar_rendimento(
            data_ref,
            float(valor_alvo),
            usuario=usuario,
            origem=origem,
            liberados=liberados,
        )
        item = {
            "data": data_ref.isoformat(),
            "acao": acao,
            "valor": float(valor_alvo),
            "anterior": atual_val,
            "ok": bool(resultado.get("ok")),
            "motivo": resultado.get("motivo") or linha.get("motivo"),
        }
        detalhes.append(item)
        if not resultado.get("ok"):
            bloqueados += 1
            continue
        if acao == "zerar":
            zerados += 1
            if pendente:
                pendentes += 1
        else:
            gravados += 1

    return {
        "gravados": gravados,
        "zerados": zerados,
        "pendentes": pendentes,
        "bloqueados": bloqueados,
        "detalhes": detalhes,
    }


def lancar_rendimento(
    dia: date,
    valor: float,
    *,
    usuario: dict,
    origem: str,
    liberados: list[str],
) -> dict:
    """Grava o total de rendimento na linha RENDIMENTOS do dia (sem apagar impostos)."""
    from . import historico, repository
    from .finance import (
        can_edit_day,
        clean_text,
        is_past_month,
        merge_with_template,
        receita_template,
    )

    if not can_edit_day(dia, liberados, autenticado=True):
        motivo = "mês histórico bloqueado" if is_past_month(dia) else "sem permissão"
        return {"ok": False, "motivo": motivo, "data": dia.isoformat(), "valor": valor}

    antes = repository.fetch_day(dia, "receita")
    linhas = merge_with_template(antes, receita_template())
    achou = False
    for row in linhas:
        if clean_text(row.get("categoria")).upper() == "RENDIMENTOS":
            row["realizada"] = float(valor)
            row["descricao"] = clean_text(row.get("descricao")) or "RENDIMENTOS"
            row["source"] = origem
            achou = True
            break
    if not achou:
        linhas.append(
            {
                "categoria": "RENDIMENTOS",
                "descricao": "RENDIMENTOS",
                "prevista": 0.0,
                "realizada": float(valor),
                "source": origem,
            }
        )

    repository.replace_day(dia, "receita", linhas, source=origem)
    historico.registrar(
        acao="rendimentos",
        data_ref=dia,
        tipo="receita",
        usuario=usuario,
        origem=origem,
        antes=antes,
        depois=linhas,
    )
    return {"ok": True, "data": dia.isoformat(), "valor": float(valor)}


def _calculo_intervalo_na_serie(dia: date) -> Optional[dict]:
    """Recalcula o intervalo que termina em `dia` com saldo econômico encadeado."""
    snaps = listar_snapshots()
    if not snaps:
        return None
    saldo_econ: Optional[float] = None
    anterior = None
    for snap in snaps:
        data_atu = _as_date(snap.get("data"))
        if data_atu is None:
            continue
        if anterior is None:
            saldo_econ = float(componentes_consolidado(snap)["consolidado"])
            anterior = snap
            continue
        data_ant = _as_date(anterior.get("data"))
        inicio_mov = data_ant + timedelta(days=1) if data_ant else data_atu
        totais = totais_operacionais(inicio_mov, data_atu)
        calculo = calcular_rendimento(
            anterior,
            snap,
            creditos=float(totais.get("creditos") or 0.0),
            despesas=float(totais.get("despesas") or 0.0),
            saldo_anterior_economico=saldo_econ,
        )
        saldo_econ = float(calculo.get("saldo_final") or 0.0)
        if data_atu == dia:
            return calculo
        anterior = snap
        if data_atu > dia:
            break
    return None


def processar_snapshots(
    snapshots: list[dict],
    *,
    usuario: dict,
    origem: str,
    liberados: list[str],
) -> list[dict]:
    """Salva snapshots e lança o rendimento contra o extrato imediatamente anterior."""
    resultados = []
    validos = []
    for s in snapshots or []:
        if not s:
            continue
        # Garante data mesmo se o import antigo mandou rodapé sem dia.
        data_s = s.get("data")
        if not data_s:
            continue
        if isinstance(data_s, str):
            try:
                s = dict(s)
                s["data"] = date.fromisoformat(data_s[:10])
            except ValueError:
                continue
        validos.append(s)
    ordenados = sorted(validos, key=lambda s: s["data"])
    vistos: set[date] = set()
    for snap in ordenados:
        dia = snap["data"]
        if dia in vistos:
            continue
        vistos.add(dia)
        salvar_snapshot(snap, origem=origem)
        anterior = snapshot_anterior(dia)
        if not anterior:
            resultados.append(
                {
                    "data": dia.isoformat(),
                    "lancado": False,
                    "motivo": "sem extrato anterior gravado para comparar",
                    "snapshot": serializar_snapshot(snap),
                }
            )
            continue
        calculo = _calculo_intervalo_na_serie(dia) or calcular_rendimento(
            anterior,
            snap,
            creditos=0.0,
            despesas=0.0,
            despesas_carregadas=0.0,
        )
        rendimento_val = calculo.get("rendimento_total")
        if (
            calculo.get("pendente")
            or rendimento_val is None
            or float(rendimento_val) < -0.009
        ):
            resultados.append(
                {
                    **serializar_calculo(calculo),
                    "lancado": False,
                    "motivo": calculo.get("motivo")
                    or "intervalo pendente de conciliação — não lança rendimento",
                    "snapshot": serializar_snapshot(snap),
                }
            )
            continue
        lancamento = lancar_rendimento(
            dia,
            float(rendimento_val or 0),
            usuario=usuario,
            origem=origem,
            liberados=liberados,
        )
        resultados.append(
            {
                **serializar_calculo(calculo),
                "lancado": bool(lancamento.get("ok")),
                "motivo": lancamento.get("motivo"),
                "snapshot": serializar_snapshot(snap),
            }
        )
    return resultados
