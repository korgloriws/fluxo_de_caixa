"""Módulo Tesouro — fluxo diário das contas do Tesouro no Banco do Brasil.

Dados da API Extratos BB (mesmo cliente do módulo Extrato BB).

As 9 contas são tratadas como um caixa só:
  - receita: crédito externo (ICMS, FPM, IPVA, arrecadação própria…);
  - dedução: COTA DAF-DÉBITO (FUNDEB) e PASEP — reduzem a receita, não são despesa;
  - estorno: devolução/estorno creditado — reduz a despesa;
  - despesa: pagamentos, TED, boletos, impostos e transferências para contas
    fora do Tesouro;
  - interna: transferência entre as contas do Tesouro (não conta);
  - aplicação: aplicação/resgate em fundo (não conta, só muda de CC para fundo).

Saldo de fechamento do dia D = saldo da CC no fim de D (linha "S A L D O") +
Invest. Resgate Autom. A API só devolve o Invest. Resgate Autom. *atual*, por
isso o saldo é gravado na consulta e corrigido pelas aplicações/resgates
posteriores a D. O melhor retrato é o consultado no dia útil seguinte.

Rendimento(D) = Saldo(D) − Saldo(dia útil anterior) − (receitas − deduções
+ estornos − despesas).
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import date, datetime, timedelta
from typing import Any, Optional

from .bb_client import BbClientError, buscar_extrato
from .finance import format_currency, parse_number
from .repository import connect

AGENCIA_PADRAO = "1633"

CONTAS_TESOURO: list[dict[str, str]] = [
    {"conta": "79489", "exibicao": "79.489-9", "nome": "Receita Transf. IPVA"},
    {"conta": "79488", "exibicao": "79.488-0", "nome": "Receita Transf. ICMS"},
    {"conta": "283141", "exibicao": "283141-4", "nome": "Receita Transf. Lei Kandir"},
    {"conta": "105203", "exibicao": "105203-9", "nome": "Receita Transf. FPM"},
    {"conta": "161334", "exibicao": "161.334-0", "nome": "Receita Simples Nacional"},
    {"conta": "79372", "exibicao": "79372-8", "nome": "Receita Transf. IPI"},
    {"conta": "73015", "exibicao": "73.015-7", "nome": "Tesouro Livre · Fonte 01500000"},
    {"conta": "73935", "exibicao": "73.935-9", "nome": "Tesouro Livre · Fonte 01501000"},
    {"conta": "73936", "exibicao": "73.936-7", "nome": "Tesouro Livre · Fonte 21753000"},
]

CATEGORIAS = {
    "receita": "Receita",
    "deducao": "Dedução (FUNDEB/PASEP)",
    "estorno": "Devolução/estorno",
    "despesa": "Despesa",
    "interna": "Transferência entre contas do Tesouro",
    "aplicacao": "Aplicação/resgate em fundo",
}

TIPOS_SALDO = {"SA", "RA", "SD", "LC", "LD"}
CODIGOS_APLICACAO = {271, 272, 345, 848, 849, 855}
RE_APLICACAO = re.compile(
    r"BB RF|APLIC|RESGATE AUTOM|RESG\.? ?AUT|INVEST\.? RESGATE|BB CDB|RENDE FACIL|BB-APLIC",
)
RE_DEVOLUCAO = re.compile(r"DEVOLU|ESTORNO")
# FUNDEB aparece como "COTA DAF-DEBITO" (ICMS/IPVA) ou "Dedução FUNDEB" (FPM).
RE_DEDUCAO = re.compile(r"DAF\s*-?\s*DEB|DEDUCAO|FUNDEB|PASEP")
CODIGO_DEDUCAO = 350
# Diferença maior que isso (fração do saldo) não é rendimento plausível de 1 dia.
LIMITE_RENDIMENTO_DIA = 0.003


def agencia() -> str:
    return (os.environ.get("TESOURO_AGENCIA") or AGENCIA_PADRAO).strip()


def _conjunto_contas() -> set[str]:
    return {c["conta"] for c in CONTAS_TESOURO}


def _num_conta(valor: Any) -> str:
    texto = re.sub(r"\D", "", str(valor or ""))
    return texto.lstrip("0") or ""


def _texto(valor: Any) -> str:
    bruto = unicodedata.normalize("NFKD", str(valor or ""))
    sem_acento = "".join(ch for ch in bruto if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", sem_acento).strip().upper()


def _data_bb(valor: Any) -> Optional[date]:
    digitos = re.sub(r"\D", "", str(valor or ""))
    if not digitos or digitos == "0":
        return None
    try:
        return datetime.strptime(digitos.zfill(8), "%d%m%Y").date()
    except ValueError:
        return None


def dia_util_anterior(dia: date) -> date:
    anterior = dia - timedelta(days=1)
    while anterior.weekday() >= 5:
        anterior -= timedelta(days=1)
    return anterior


def dias_uteis_entre(inicio: date, fim: date) -> int:
    """Dias úteis em (inicio, fim]."""
    if fim <= inicio:
        return 0
    total = 0
    atual = inicio + timedelta(days=1)
    while atual <= fim:
        if atual.weekday() < 5:
            total += 1
        atual += timedelta(days=1)
    return total


def _eh_saldo(item: dict) -> bool:
    tipo = str(item.get("indicadorTipoLancamento") or "").strip().upper()
    if tipo in TIPOS_SALDO:
        return True
    hist = _texto(item.get("textoDescricaoSubHistorico"))
    codigo = int(parse_number(item.get("codigoHistorico")) or 0)
    return codigo == 999 or hist in {"SALDO ANTERIOR", "S A L D O", "SALDO DO DIA", "SALDO"}


def classificar(item: dict) -> Optional[str]:
    """Categoria do lançamento no fluxo do Tesouro (None = saldo/futuro)."""
    tipo = str(item.get("indicadorTipoLancamento") or "").strip().upper()
    if _eh_saldo(item) or tipo not in {"1", ""}:
        return None

    sinal = str(item.get("indicadorSinalLancamento") or "").strip().upper()
    hist = _texto(item.get("textoDescricaoSubHistorico"))
    comp = _texto(item.get("textoInformacaoComplementar"))
    codigo = int(parse_number(item.get("codigoHistorico")) or 0)

    if codigo in CODIGOS_APLICACAO or RE_APLICACAO.search(hist) or (
        "BB RF" in comp and not RE_DEVOLUCAO.search(hist)
    ):
        return "aplicacao"

    contra = _num_conta(item.get("numeroContaContrapartida"))
    ag_contra = _num_conta(item.get("codigoAgenciaContrapartida"))
    if contra and contra in _conjunto_contas() and ag_contra in {"", _num_conta(agencia())}:
        return "interna"

    if sinal == "D" and (codigo == CODIGO_DEDUCAO or RE_DEDUCAO.search(hist)):
        return "deducao"
    if sinal == "C" and RE_DEVOLUCAO.search(hist):
        return "estorno"
    return "receita" if sinal == "C" else "despesa"


def _valor_assinado(item: dict) -> float:
    valor = abs(float(parse_number(item.get("valorLancamento")) or 0.0))
    sinal = str(item.get("indicadorSinalLancamento") or "").strip().upper()
    return -valor if sinal == "D" else valor


# ------------------------------------------------------------------
# Persistência
# ------------------------------------------------------------------


def init_db() -> None:
    with connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tesouro_dias (
                data DATE PRIMARY KEY,
                receitas REAL DEFAULT 0,
                deducoes REAL DEFAULT 0,
                estornos REAL DEFAULT 0,
                despesas REAL DEFAULT 0,
                movimentos_json TEXT,
                saldo_total REAL,
                saldo_json TEXT,
                saldo_rank INTEGER,
                saldo_consultado_em TEXT,
                atualizado_em TEXT
            )
            """
        )


def _rank_saldo(dia: date, consultado: date) -> int:
    """Menor = melhor. Dia útil seguinte é o retrato de fechamento."""
    gap = dias_uteis_entre(dia, consultado)
    if gap <= 0:
        return 999  # consulta no próprio dia: saldo parcial
    return gap


def _ler_dia(dia: date) -> Optional[dict]:
    init_db()
    with connect() as conn:
        row = conn.execute("SELECT * FROM tesouro_dias WHERE data = ?", (dia.isoformat(),)).fetchone()
    if not row:
        return None
    saida = dict(row)
    saida["movimentos"] = json.loads(saida.pop("movimentos_json") or "{}")
    saida["saldos"] = json.loads(saida.pop("saldo_json") or "{}")
    return saida


def _gravar_dia(dia: date, totais: dict, por_conta: dict, saldos: dict, rank: int, agora: datetime) -> None:
    init_db()
    existente = _ler_dia(dia)
    trocar_saldo = existente is None or existente.get("saldo_rank") is None or rank < int(existente["saldo_rank"])
    saldo_total = round(sum(float(s.get("total") or 0.0) for s in saldos.values()), 2)
    with connect() as conn:
        if existente is None:
            conn.execute(
                """
                INSERT INTO tesouro_dias (
                    data, receitas, deducoes, estornos, despesas, movimentos_json,
                    saldo_total, saldo_json, saldo_rank, saldo_consultado_em, atualizado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dia.isoformat(),
                    totais["receita"],
                    totais["deducao"],
                    totais["estorno"],
                    totais["despesa"],
                    json.dumps(por_conta, ensure_ascii=False),
                    saldo_total,
                    json.dumps(saldos, ensure_ascii=False),
                    rank,
                    agora.isoformat(timespec="seconds"),
                    agora.isoformat(timespec="seconds"),
                ),
            )
            return
        conn.execute(
            """
            UPDATE tesouro_dias
               SET receitas = ?, deducoes = ?, estornos = ?, despesas = ?,
                   movimentos_json = ?, atualizado_em = ?
             WHERE data = ?
            """,
            (
                totais["receita"],
                totais["deducao"],
                totais["estorno"],
                totais["despesa"],
                json.dumps(por_conta, ensure_ascii=False),
                agora.isoformat(timespec="seconds"),
                dia.isoformat(),
            ),
        )
        if trocar_saldo:
            conn.execute(
                """
                UPDATE tesouro_dias
                   SET saldo_total = ?, saldo_json = ?, saldo_rank = ?, saldo_consultado_em = ?
                 WHERE data = ?
                """,
                (
                    saldo_total,
                    json.dumps(saldos, ensure_ascii=False),
                    rank,
                    agora.isoformat(timespec="seconds"),
                    dia.isoformat(),
                ),
            )


# ------------------------------------------------------------------
# Consulta
# ------------------------------------------------------------------


def _modo() -> str:
    from .bb_extrato import get_modo

    return get_modo()


def _normalizar_lancamento(item: dict, conta: dict, categoria: str) -> dict:
    data_l = _data_bb(item.get("dataLancamento"))
    valor = abs(float(parse_number(item.get("valorLancamento")) or 0.0))
    sinal = str(item.get("indicadorSinalLancamento") or "").strip().upper()
    contra = _num_conta(item.get("numeroContaContrapartida"))
    return {
        "data": data_l.isoformat() if data_l else None,
        "data_exibicao": data_l.strftime("%d/%m/%Y") if data_l else "—",
        "conta": conta["conta"],
        "conta_exibicao": conta["exibicao"],
        "conta_nome": conta["nome"],
        "sinal": sinal,
        "valor": round(valor, 2),
        "valor_exibicao": format_currency(valor),
        "historico": str(item.get("textoDescricaoSubHistorico") or "").strip() or "—",
        "complemento": str(item.get("textoInformacaoComplementar") or "").strip(),
        "documento": str(item.get("numeroDocumento") or "").strip(),
        "codigo_historico": int(parse_number(item.get("codigoHistorico")) or 0),
        "contrapartida": f"{_num_conta(item.get('codigoAgenciaContrapartida'))}/{contra}" if contra else "",
        "categoria": categoria,
        "categoria_rotulo": CATEGORIAS[categoria],
    }


def _processar_conta(conta: dict, brutos: list[dict], dia: date, inicio_intervalo: date) -> dict:
    """Totais do intervalo (inicio_intervalo..dia) e saldo de fechamento de `dia`."""
    totais = {k: 0.0 for k in CATEGORIAS}
    lancamentos: list[dict] = []
    saldo_cc_fim: Optional[float] = None
    sa = ra = None
    aplic_posterior = 0.0
    movimento_posterior = False

    for item in brutos:
        tipo = str(item.get("indicadorTipoLancamento") or "").strip().upper()
        if tipo == "SA":
            sa = _valor_assinado(item)
            continue
        if tipo == "RA":
            ra = abs(float(parse_number(item.get("valorLancamento")) or 0.0))
            continue
        data_l = _data_bb(item.get("dataLancamento"))
        if data_l is None:
            continue

        if _eh_saldo(item):
            # Último saldo da CC até o dia (S A L D O ou Saldo Anterior).
            if data_l <= dia:
                saldo_cc_fim = _valor_assinado(item)
            continue

        categoria = classificar(item)
        if categoria is None:
            continue
        if data_l > dia:
            movimento_posterior = True
            if categoria == "aplicacao":
                aplic_posterior += _valor_assinado(item)
            continue
        if data_l < inicio_intervalo:
            continue
        totais[categoria] += abs(_valor_assinado(item))
        lancamentos.append(_normalizar_lancamento(item, conta, categoria))

    # Conta sem fundo (ICMS, FPM…) não traz a linha Invest. Resgate Autom.
    if ra is None:
        ra = 0.0
    # Desfaz o que entrou/saiu do fundo depois de D: aplicação (débito na CC)
    # aumentou o fundo; resgate (crédito na CC) diminuiu.
    ra_fim = round(ra + aplic_posterior, 2)
    cc_fim = round(saldo_cc_fim or 0.0, 2)
    saldo = {
        "saldo_cc": cc_fim,
        "invest_resgate_auto": ra_fim,
        "invest_resgate_auto_atual": ra,
        "saldo_atual_cc": sa,
        "ajuste_posterior": round(aplic_posterior, 2),
        "movimento_posterior": movimento_posterior,
        "total": round(cc_fim + ra_fim, 2),
    }
    return {
        "totais": {k: round(v, 2) for k, v in totais.items()},
        "lancamentos": lancamentos,
        "saldo": saldo,
    }


def consultar_dia(dia: date, *, hoje: Optional[date] = None, agora: Optional[datetime] = None) -> dict:
    hoje = hoje or date.today()
    agora = agora or datetime.now()
    anterior = dia_util_anterior(dia)
    inicio_intervalo = anterior + timedelta(days=1)
    modo = _modo()

    base = {
        "data": dia.isoformat(),
        "data_anterior": anterior.isoformat(),
        "modo": modo,
        "categorias": CATEGORIAS,
        "contas": [],
        "lancamentos": [],
        "erros": [],
    }
    if modo != "producao":
        base["aviso"] = (
            "O módulo Tesouro usa a API real do BB. Configure BB_MODO=producao "
            "(credenciais e certificado) para consultar."
        )
        base["resumo"] = None
        return base
    if dia > hoje:
        base["aviso"] = "Data futura — escolha hoje ou um dia anterior."
        base["resumo"] = None
        return base

    contas_saida = []
    lancamentos: list[dict] = []
    totais = {k: 0.0 for k in CATEGORIAS}
    saldos: dict[str, dict] = {}
    erros = []

    for conta in CONTAS_TESOURO:
        try:
            brutos, _meta = buscar_extrato(
                inicio=inicio_intervalo,
                fim=hoje,
                contas=[(agencia(), conta["conta"])],
            )
        except BbClientError as exc:
            erros.append({"conta": conta["exibicao"], "erro": str(exc)})
            contas_saida.append({**conta, "erro": str(exc)})
            continue

        proc = _processar_conta(conta, brutos, dia, inicio_intervalo)
        for chave, valor in proc["totais"].items():
            totais[chave] += valor
        lancamentos.extend(proc["lancamentos"])
        saldos[conta["conta"]] = proc["saldo"]
        contas_saida.append(
            {
                **conta,
                "totais": proc["totais"],
                "saldo": proc["saldo"],
                "qtd_lancamentos": len(proc["lancamentos"]),
            }
        )

    totais = {k: round(v, 2) for k, v in totais.items()}
    completo = not erros and all(s.get("total") is not None for s in saldos.values())
    rank = _rank_saldo(dia, hoje)
    if not erros:
        por_conta = {c["conta"]: c.get("totais") for c in contas_saida}
        _gravar_dia(
            dia,
            totais,
            por_conta,
            saldos if completo else {},
            rank if completo else 10_000,
            agora,
        )

    lancamentos.sort(key=lambda r: (r["data"] or "", r["conta"], r["sinal"], -r["valor"]))
    base.update(
        {
            "contas": contas_saida,
            "lancamentos": lancamentos,
            "erros": erros,
            "resumo": montar_resumo(dia, totais_api=totais),
        }
    )
    if erros:
        base["aviso"] = f"Falha em {len(erros)} conta(s) — o dia não foi gravado. Tente de novo."
    return base


def _fluxo_liquido(totais: dict) -> float:
    return round(
        float(totais.get("receitas") or totais.get("receita") or 0.0)
        - float(totais.get("deducoes") or totais.get("deducao") or 0.0)
        + float(totais.get("estornos") or totais.get("estorno") or 0.0)
        - float(totais.get("despesas") or totais.get("despesa") or 0.0),
        2,
    )


def _qualidade(rank: Optional[int]) -> str:
    if rank is None or rank >= 10_000:
        return "indisponivel"
    if rank == 1:
        return "fechamento"
    if rank >= 999:
        return "parcial"
    return "estimado"


def montar_resumo(dia: date, *, totais_api: Optional[dict] = None) -> dict:
    """Saldos gravados + fluxo do dia + rendimento contra o dia útil anterior."""
    registro = _ler_dia(dia) or {}
    anterior = _ler_dia(dia_util_anterior(dia)) or {}
    totais = {
        "receitas": float((totais_api or {}).get("receita", registro.get("receitas") or 0.0)),
        "deducoes": float((totais_api or {}).get("deducao", registro.get("deducoes") or 0.0)),
        "estornos": float((totais_api or {}).get("estorno", registro.get("estornos") or 0.0)),
        "despesas": float((totais_api or {}).get("despesa", registro.get("despesas") or 0.0)),
    }
    fluxo = _fluxo_liquido(totais)
    saldo_final = registro.get("saldo_total") if registro.get("saldos") else None
    saldo_anterior = anterior.get("saldo_total") if anterior.get("saldos") else None

    qual_atual = _qualidade(registro.get("saldo_rank") if registro.get("saldos") else None)
    qual_ant = _qualidade(anterior.get("saldo_rank") if anterior.get("saldos") else None)

    rendimento = None
    situacao = "sem_saldo_anterior" if saldo_anterior is None else "sem_saldo"
    # Dois saldos reconstruídos da mesma consulta partem do mesmo aplicado
    # atual: a diferença é só o fluxo e o rendimento some.
    mesma_consulta = (
        saldo_final is not None
        and saldo_anterior is not None
        and str(registro.get("saldo_consultado_em") or "")[:10]
        == str(anterior.get("saldo_consultado_em") or "")[:10]
    )
    if mesma_consulta:
        situacao = "mesma_consulta"
    elif saldo_final is not None and saldo_anterior is not None:
        rendimento = round(float(saldo_final) - float(saldo_anterior) - fluxo, 2)
        limite = max(abs(float(saldo_anterior)) * LIMITE_RENDIMENTO_DIA, 50_000.0)
        if abs(rendimento) > limite or rendimento < -0.009:
            situacao = "conferir"
        elif "parcial" in (qual_atual, qual_ant):
            situacao = "parcial"
        elif "estimado" in (qual_atual, qual_ant):
            situacao = "estimado"
        else:
            situacao = "ok"

    return {
        "receitas": round(totais["receitas"], 2),
        "deducoes": round(totais["deducoes"], 2),
        "receita_liquida": round(totais["receitas"] - totais["deducoes"], 2),
        "estornos": round(totais["estornos"], 2),
        "despesas": round(totais["despesas"], 2),
        "fluxo_liquido": fluxo,
        "saldo_anterior": saldo_anterior,
        "saldo_final": saldo_final,
        "saldo_esperado": None if saldo_anterior is None else round(float(saldo_anterior) + fluxo, 2),
        "rendimento": rendimento,
        "situacao_rendimento": situacao,
        "qualidade_saldo": qual_atual,
        "qualidade_saldo_anterior": qual_ant,
        "saldo_consultado_em": registro.get("saldo_consultado_em"),
        "saldo_anterior_consultado_em": anterior.get("saldo_consultado_em"),
    }


def capturar_fechamento_pendente(*, hoje: Optional[date] = None) -> Optional[dict]:
    """Grava o fechamento do dia útil anterior se ainda não houver o retrato ideal."""
    hoje = hoje or date.today()
    if hoje.weekday() >= 5 or _modo() != "producao":
        return None
    dia = dia_util_anterior(hoje)
    registro = _ler_dia(dia)
    if registro and registro.get("saldos") and int(registro.get("saldo_rank") or 0) == 1:
        return None
    return consultar_dia(dia, hoje=hoje)


def iniciar_captura_automatica() -> None:
    """Thread que tenta o fechamento de D-1 nas manhãs de dia útil (6h–11h)."""
    import threading
    import time

    if (os.environ.get("TESOURO_CAPTURA_AUTO") or "1").strip() in {"0", "false", "nao", "não"}:
        return

    def laco() -> None:
        while True:
            agora = datetime.now()
            if 6 <= agora.hour < 11:
                try:
                    capturar_fechamento_pendente()
                except Exception:  # noqa: BLE001 — nova tentativa no próximo ciclo
                    pass
            time.sleep(30 * 60)

    threading.Thread(target=laco, name="tesouro-captura", daemon=True).start()


def historico(inicio: date, fim: date) -> dict:
    init_db()
    with connect() as conn:
        rows = conn.execute(
            "SELECT data FROM tesouro_dias WHERE data BETWEEN ? AND ? ORDER BY data",
            (inicio.isoformat(), fim.isoformat()),
        ).fetchall()
    linhas = []
    for row in rows:
        dia = date.fromisoformat(row["data"])
        linhas.append({"data": dia.isoformat(), **montar_resumo(dia)})
    soma = lambda chave: round(sum(float(l.get(chave) or 0.0) for l in linhas), 2)  # noqa: E731
    return {
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat(),
        "linhas": linhas,
        "totais": {
            "receita_liquida": soma("receita_liquida"),
            "despesas": soma("despesas"),
            "estornos": soma("estornos"),
            "rendimento": round(
                sum(
                    float(l["rendimento"])
                    for l in linhas
                    if l.get("rendimento") is not None and l.get("situacao_rendimento") in {"ok", "estimado"}
                ),
                2,
            ),
        },
    }
