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
import sqlite3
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

# Contas da Caixa: sem API, os valores do dia são digitados na tela.
CONTAS_CAIXA: list[dict[str, Any]] = [
    {"conta": "574432057", "exibicao": "100-2 / 574432057-8", "nome": "Caixa · Tesouro Arrecadação", "manual": True},
    {"conta": "574432072", "exibicao": "1000-1 / 574432072-1", "nome": "Caixa · Tesouro Livre", "manual": True},
]
CAMPOS_MANUAIS = ("receita", "deducao", "despesa", "saldo_cc", "aplicado")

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
        colunas = {r["name"] for r in conn.execute("PRAGMA table_info(tesouro_dias)")}
        if "saldo_fonte" not in colunas:
            conn.execute("ALTER TABLE tesouro_dias ADD COLUMN saldo_fonte TEXT")
        for col, tipo in (
            ("status", "TEXT"),
            ("snapshot_json", "TEXT"),
            ("fechado_em", "TEXT"),
            ("conferido_em", "TEXT"),
            ("conferido_por", "TEXT"),
        ):
            if col not in colunas:
                conn.execute(f"ALTER TABLE tesouro_dias ADD COLUMN {col} {tipo}")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tesouro_manual (
                data DATE NOT NULL,
                conta TEXT NOT NULL,
                receita REAL,
                deducao REAL,
                despesa REAL,
                saldo_cc REAL,
                aplicado REAL,
                atualizado_em TEXT,
                atualizado_por TEXT,
                PRIMARY KEY (data, conta)
            )
            """
        )


FONTE_SALDO_CALCULO = "calculo"
# Legado: registros antigos com fonte "conta".
FONTE_SALDO_CONTA = "conta"
STATUS_ABERTO = "aberto"
STATUS_FECHADO = "fechado"
STATUS_CONFERIDO = "conferido"
_STATUS_IMUTAVEL = {STATUS_FECHADO, STATUS_CONFERIDO}


def _ler_dia(dia: date) -> Optional[dict]:
    init_db()
    with connect() as conn:
        row = conn.execute("SELECT * FROM tesouro_dias WHERE data = ?", (dia.isoformat(),)).fetchone()
    if not row:
        return None
    saida = dict(row)
    saida["movimentos"] = json.loads(saida.pop("movimentos_json") or "{}")
    saida["saldos"] = json.loads(saida.pop("saldo_json") or "{}")
    snapshot_raw = saida.pop("snapshot_json", None)
    saida["snapshot"] = json.loads(snapshot_raw) if snapshot_raw else None
    return saida


def dia_imutavel(dia: date) -> bool:
    reg = _ler_dia(dia)
    return bool(reg and reg.get("status") in _STATUS_IMUTAVEL and reg.get("snapshot"))


def dia_conferido(dia: date) -> bool:
    reg = _ler_dia(dia)
    return bool(reg and reg.get("status") == STATUS_CONFERIDO)


def _snapshot_de_resposta(dados: dict) -> dict:
    return {
        "contas": dados.get("contas") or [],
        "lancamentos": dados.get("lancamentos") or [],
        "resumo": dados.get("resumo"),
        "rendimento_contas": dados.get("rendimento_contas"),
        "por_conta": {
            c["conta"]: {**c.get("totais", {}), "interna_liquida": c.get("interna_liquida", 0.0)}
            for c in (dados.get("contas") or [])
            if "erro" not in c
        },
    }


def _resposta_do_snapshot(registro: dict, dia: date, *, hoje: date, agora: datetime) -> dict:
    snap = registro["snapshot"] or {}
    status = registro.get("status")
    avisos = []
    if status == STATUS_CONFERIDO:
        avisos.append(
            f"Dia conferido em {registro.get('conferido_em', '')[:16].replace('T', ' ')} "
            f"por {registro.get('conferido_por') or '—'}. Valores congelados no banco local — "
            "novas consultas à API não alteram este dia."
        )
    elif status == STATUS_FECHADO:
        avisos.append(
            f"Dia fechado às 20h em {registro.get('fechado_em', '')[:16].replace('T', ' ')}. "
            "Lançamentos do BB ficam congelados; as contas da Caixa ainda podem ser digitadas até conferir o dia."
        )
    dados = {
        "data": dia.isoformat(),
        "data_anterior": dia_util_anterior(dia).isoformat(),
        "modo": _modo(),
        "categorias": CATEGORIAS,
        "contas": snap.get("contas") or [],
        "lancamentos": snap.get("lancamentos") or [],
        "erros": [],
        "resumo": snap.get("resumo"),
        "rendimento_contas": snap.get("rendimento_contas"),
        "fechamento": info_fechamento(dia, hoje=hoje, agora=agora),
        "status": status,
        "fechado_em": registro.get("fechado_em"),
        "conferido_em": registro.get("conferido_em"),
        "conferido_por": registro.get("conferido_por"),
        "imutavel": True,
        "aviso": " ".join(avisos) if avisos else None,
    }
    return _mesclar_caixa_na_resposta(dados, dia)


def _totais_caixa_para_conta(m: dict) -> dict:
    t = m.get("totais") or {}
    return {
        "receita": float(t.get("receita") or 0.0),
        "deducao": float(t.get("deducao") or 0.0),
        "estorno": 0.0,
        "despesa": float(t.get("despesa") or 0.0),
        "interna": 0.0,
        "aplicacao": 0.0,
    }


def _mesclar_caixa_na_resposta(dados: dict, dia: date) -> dict:
    """Atualiza contas da Caixa, resumo e rendimento com o que está em tesouro_manual."""
    manual = manual_do_dia(dia)
    contas: list[dict] = []
    vistos: set[str] = set()
    for c in dados.get("contas") or []:
        if c.get("manual"):
            vistos.add(c["conta"])
            m = manual[c["conta"]]
            totais = _totais_caixa_para_conta(m)
            contas.append(
                {
                    **c,
                    "manual": True,
                    "valores": m["valores"],
                    "saldo": m["saldo"],
                    "totais": totais,
                    "interna_liquida": 0.0,
                    "atualizado_em": m.get("atualizado_em"),
                    "atualizado_por": m.get("atualizado_por"),
                }
            )
        else:
            contas.append(c)
    for conta in CONTAS_CAIXA:
        if conta["conta"] in vistos:
            continue
        m = manual[conta["conta"]]
        totais = _totais_caixa_para_conta(m)
        contas.append(
            {
                **conta,
                "manual": True,
                "valores": m["valores"],
                "saldo": m["saldo"],
                "totais": totais,
                "interna_liquida": 0.0,
                "atualizado_em": m.get("atualizado_em"),
                "atualizado_por": m.get("atualizado_por"),
                "qtd_lancamentos": 0,
            }
        )
    reg = _ler_dia(dia) or {}
    por_conta = reg.get("movimentos") or {}
    snap = reg.get("snapshot") or {}
    if not por_conta and snap.get("por_conta"):
        por_conta = snap["por_conta"]
    dados = {**dados, "contas": contas}
    caixa_digitada = any(m.get("atualizado_em") for m in manual.values())
    if reg.get("saldos") or caixa_digitada:
        dados["resumo"] = montar_resumo(dia, por_conta=por_conta)
        dados["rendimento_contas"] = rendimento_por_conta(dia, por_conta)
    return dados


def _persistir_caixa_no_snapshot(dia: date) -> None:
    reg = _ler_dia(dia)
    if not reg or not reg.get("snapshot"):
        return
    por_conta = reg.get("movimentos") or {}
    snap = json.loads(json.dumps(reg["snapshot"]))
    manual = manual_do_dia(dia)
    contas: list[dict] = []
    for c in snap.get("contas") or []:
        if c.get("manual"):
            m = manual[c["conta"]]
            totais = _totais_caixa_para_conta(m)
            contas.append(
                {
                    **c,
                    "valores": m["valores"],
                    "saldo": m["saldo"],
                    "totais": totais,
                    "atualizado_em": m.get("atualizado_em"),
                    "atualizado_por": m.get("atualizado_por"),
                }
            )
        else:
            contas.append(c)
    snap["contas"] = contas
    snap["resumo"] = montar_resumo(dia, por_conta=por_conta)
    snap["rendimento_contas"] = rendimento_por_conta(dia, por_conta)
    with connect() as conn:
        conn.execute(
            "UPDATE tesouro_dias SET snapshot_json = ? WHERE data = ?",
            (json.dumps(snap, ensure_ascii=False), dia.isoformat()),
        )


def _congelar_dia(dia: date, dados: dict, *, status: str, agora: datetime, usuario: str = "") -> None:
    snap = _snapshot_de_resposta(dados)
    existente = _ler_dia(dia)
    if existente and existente.get("status") == STATUS_CONFERIDO:
        return
    with connect() as conn:
        conn.execute(
            """
            UPDATE tesouro_dias
               SET status = ?, snapshot_json = ?, fechado_em = COALESCE(fechado_em, ?),
                   conferido_em = ?, conferido_por = ?
             WHERE data = ?
            """,
            (
                status,
                json.dumps(snap, ensure_ascii=False),
                agora.isoformat(timespec="seconds"),
                agora.isoformat(timespec="seconds") if status == STATUS_CONFERIDO else None,
                usuario if status == STATUS_CONFERIDO else None,
                dia.isoformat(),
            ),
        )


def fechar_dia(dia: date, dados: dict, *, agora: Optional[datetime] = None) -> None:
    """Grava snapshot no fechamento (20h) — depois disso o dia não muda mais."""
    agora = agora or datetime.now()
    reg = _ler_dia(dia)
    if reg and reg.get("status") in _STATUS_IMUTAVEL:
        return
    _congelar_dia(dia, dados, status=STATUS_FECHADO, agora=agora)


def _montar_dados_locais(dia: date, *, hoje: date) -> Optional[dict]:
    """Reconstrói o dia só com o que já está no SQLite (sem API)."""
    reg = _ler_dia(dia)
    if not reg:
        return None
    por_conta = reg.get("movimentos") or {}
    saldos_dia = reg.get("saldos") or {}
    manual = manual_do_dia(dia)
    contas_saida = []
    for conta in CONTAS_TESOURO:
        mov = por_conta.get(conta["conta"]) or {}
        totais = {
            "receita": float(mov.get("receita") or 0.0),
            "deducao": float(mov.get("deducao") or 0.0),
            "estorno": float(mov.get("estorno") or 0.0),
            "despesa": float(mov.get("despesa") or 0.0),
            "interna": float(mov.get("interna") or 0.0),
            "aplicacao": float(mov.get("aplicacao") or 0.0),
        }
        saldo = saldos_dia.get(conta["conta"])
        contas_saida.append(
            {
                **conta,
                "totais": totais,
                "interna_liquida": float(mov.get("interna_liquida") or 0.0),
                "saldo": saldo,
                "qtd_lancamentos": 0,
            }
        )
    for conta in CONTAS_CAIXA:
        m = manual[conta["conta"]]
        contas_saida.append(
            {
                **conta,
                "manual": True,
                "totais": {**{k: 0.0 for k in CATEGORIAS}, **{k: m["totais"][k] for k in ("receita", "deducao", "despesa")}},
                "interna_liquida": 0.0,
                "valores": m["valores"],
                "saldo": m["saldo"],
                "atualizado_em": m["atualizado_em"],
                "atualizado_por": m["atualizado_por"],
                "qtd_lancamentos": 0,
            }
        )
    snap_velho = reg.get("snapshot") or {}
    return {
        "data": dia.isoformat(),
        "data_anterior": dia_util_anterior(dia).isoformat(),
        "contas": contas_saida,
        "lancamentos": snap_velho.get("lancamentos") or [],
        "erros": [],
        "resumo": montar_resumo(dia, hoje=hoje, por_conta=por_conta),
        "rendimento_contas": rendimento_por_conta(dia, por_conta, hoje=hoje, manual=manual),
    }


def _garantir_fechamento_local(dia: date, *, hoje: date, agora: datetime) -> dict:
    """Dia passado ainda aberto: congela o que está no banco sem nova consulta à API."""
    reg = _ler_dia(dia)
    if reg and reg.get("status") in _STATUS_IMUTAVEL and reg.get("snapshot"):
        return _resposta_do_snapshot(reg, dia, hoje=hoje, agora=agora)
    dados = _montar_dados_locais(dia, hoje=hoje)
    if dados is None:
        return {
            "data": dia.isoformat(),
            "data_anterior": dia_util_anterior(dia).isoformat(),
            "modo": _modo(),
            "categorias": CATEGORIAS,
            "contas": [],
            "lancamentos": [],
            "erros": [],
            "resumo": None,
            "aviso": "Dia sem registro local — não houve consulta no próprio dia para fechar às 20h.",
            "fechamento": info_fechamento(dia, hoje=hoje, agora=agora),
            "status": STATUS_ABERTO,
            "imutavel": False,
        }
    fechar_dia(dia, dados, agora=agora)
    return _resposta_do_snapshot(_ler_dia(dia) or {}, dia, hoje=hoje, agora=agora)


def conferir_dia(dia: date, *, usuario: str = "", hoje: Optional[date] = None, agora: Optional[datetime] = None) -> dict:
    """Consulta uma última vez, congela no SQLite e trava o dia."""
    hoje = hoje or date.today()
    agora = agora or datetime.now()
    if dia >= hoje:
        raise ValueError("Só é possível conferir dias anteriores ao corrente.")
    reg = _ler_dia(dia)
    if reg and reg.get("status") == STATUS_CONFERIDO:
        return _resposta_do_snapshot(reg, dia, hoje=hoje, agora=agora)
    dados = _consultar_dia_api(dia, hoje=hoje, agora=agora)
    if dados.get("erros"):
        raise ValueError(f"Não foi possível conferir: falha em {len(dados['erros'])} conta(s).")
    if not dados.get("contas"):
        raise ValueError("Nenhum dado para conferir.")
    _congelar_dia(dia, dados, status=STATUS_CONFERIDO, agora=agora, usuario=usuario)
    reg = _ler_dia(dia)
    return _resposta_do_snapshot(reg, dia, hoje=hoje, agora=agora)


def saldo_vigente(dia: date) -> Optional[dict]:
    """Saldo gravado em `dia` ou, na falta, o último dia anterior (aba Rendimento / Caixa)."""
    init_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT data, saldo_total, saldo_json, saldo_consultado_em
              FROM tesouro_dias
             WHERE data = ? AND saldo_total IS NOT NULL AND saldo_json IS NOT NULL
            """,
            (dia.isoformat(),),
        ).fetchone()
        if not row:
            row = conn.execute(
                """
                SELECT data, saldo_total, saldo_json, saldo_consultado_em
                  FROM tesouro_dias
                 WHERE data < ? AND saldo_total IS NOT NULL AND saldo_json IS NOT NULL
                 ORDER BY data DESC
                 LIMIT 1
                """,
                (dia.isoformat(),),
            ).fetchone()
    if not row:
        return None
    return {
        "data": row["data"],
        "total": row["saldo_total"],
        "saldos": json.loads(row["saldo_json"] or "{}"),
        "consultado_em": row["saldo_consultado_em"],
        "repetido": row["data"] != dia.isoformat(),
    }


def _rank_saldo(dia: date, consultado: date) -> int:
    """Menor = melhor. Dia útil seguinte é o retrato de fechamento."""
    gap = dias_uteis_entre(dia, consultado)
    if gap <= 0:
        return 999
    return gap


def _num_ou_none(valor: Any) -> Optional[float]:
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    if isinstance(valor, (int, float)):
        return round(float(valor), 2)
    return round(float(parse_number(valor)), 2)


def _campo_manual_gravar(campo: str, bruto: Any, existente: Optional[sqlite3.Row]) -> Optional[float]:
    """Campo vazio em saldo/aplicado mantém o que já estava gravado no dia."""
    parsed = _num_ou_none(bruto)
    if parsed is not None:
        return parsed
    if campo in ("saldo_cc", "aplicado") and existente is not None:
        antigo = existente[campo]
        return round(float(antigo), 2) if antigo is not None else None
    return None


def salvar_manual(dia: date, conta: str, valores: dict, *, usuario: str = "", agora: Optional[datetime] = None) -> dict:
    """Grava os valores digitados de uma conta da Caixa no dia (campo vazio = não informado)."""
    if dia_conferido(dia):
        raise ValueError("Dia conferido — não é possível alterar valores da Caixa.")
    if conta not in {c["conta"] for c in CONTAS_CAIXA}:
        raise ValueError("Só as contas da Caixa aceitam valores digitados.")
    agora = agora or datetime.now()
    init_db()
    with connect() as conn:
        existente = conn.execute(
            "SELECT * FROM tesouro_manual WHERE data = ? AND conta = ?",
            (dia.isoformat(), conta),
        ).fetchone()
        linha = {campo: _campo_manual_gravar(campo, valores.get(campo), existente) for campo in CAMPOS_MANUAIS}
        for campo, valor in linha.items():
            if valor is not None and valor < 0 and campo != "saldo_cc":
                raise ValueError(f"O campo {campo} não pode ser negativo.")
        conn.execute(
            """
            INSERT INTO tesouro_manual (data, conta, receita, deducao, despesa, saldo_cc, aplicado, atualizado_em, atualizado_por)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(data, conta) DO UPDATE SET
                receita = excluded.receita, deducao = excluded.deducao, despesa = excluded.despesa,
                saldo_cc = excluded.saldo_cc, aplicado = excluded.aplicado,
                atualizado_em = excluded.atualizado_em, atualizado_por = excluded.atualizado_por
            """,
            (dia.isoformat(), conta, *(linha[c] for c in CAMPOS_MANUAIS), agora.isoformat(timespec="seconds"), usuario),
        )
    _persistir_caixa_no_snapshot(dia)
    return manual_do_dia(dia)[conta]


def manual_do_dia(dia: date) -> dict[str, dict]:
    """Valores digitados das contas da Caixa: movimento do próprio dia e saldo vigente.

    Dia sem saldo digitado repete o último saldo informado (marcado como repetido).
    """
    init_db()
    saida: dict[str, dict] = {}
    with connect() as conn:
        for conta in CONTAS_CAIXA:
            do_dia = conn.execute(
                "SELECT * FROM tesouro_manual WHERE data = ? AND conta = ?",
                (dia.isoformat(), conta["conta"]),
            ).fetchone()
            ultimo_saldo = conn.execute(
                """
                SELECT data, saldo_cc, aplicado, atualizado_em FROM tesouro_manual
                 WHERE conta = ? AND data <= ? AND (saldo_cc IS NOT NULL OR aplicado IS NOT NULL)
                 ORDER BY data DESC LIMIT 1
                """,
                (conta["conta"], dia.isoformat()),
            ).fetchone()
            valores = {c: (do_dia[c] if do_dia else None) for c in CAMPOS_MANUAIS}
            saldo = None
            if ultimo_saldo:
                cc = float(ultimo_saldo["saldo_cc"] or 0.0)
                aplicado = float(ultimo_saldo["aplicado"] or 0.0)
                saldo = {
                    "saldo_cc": round(cc, 2),
                    "invest_resgate_auto": round(aplicado, 2),
                    "total": round(cc + aplicado, 2),
                    "data": ultimo_saldo["data"],
                    "repetido": ultimo_saldo["data"] != dia.isoformat(),
                    "consultado_em": ultimo_saldo["atualizado_em"],
                }
            saida[conta["conta"]] = {
                "valores": valores,
                "totais": {
                    "receita": float(valores["receita"] or 0.0),
                    "deducao": float(valores["deducao"] or 0.0),
                    "estorno": 0.0,
                    "despesa": float(valores["despesa"] or 0.0),
                    "interna_liquida": 0.0,
                },
                "saldo": saldo,
                "atualizado_em": do_dia["atualizado_em"] if do_dia else None,
                "atualizado_por": do_dia["atualizado_por"] if do_dia else None,
            }
    return saida


def _gravar_dia(
    dia: date,
    totais: dict,
    por_conta: dict,
    saldos: Optional[dict],
    agora: datetime,
    *,
    rank: Optional[int] = None,
    forcar: bool = False,
) -> None:
    """Grava fluxo do dia; saldo reconstruído da consulta (rank menor = retrato melhor)."""
    init_db()
    existente = _ler_dia(dia)
    if not forcar and existente and existente.get("status") in _STATUS_IMUTAVEL:
        return
    if rank is None and saldos:
        rank = _rank_saldo(dia, agora.date())
    saldo_total = round(sum(float(s.get("total") or 0.0) for s in saldos.values()), 2) if saldos else None
    rank_existente = int(existente["saldo_rank"]) if existente and existente.get("saldo_rank") is not None else None
    trocar_saldo = bool(
        saldos
        and (
            forcar
            or existente is None
            or rank_existente is None
            or int(rank) < rank_existente
            or int(rank) >= 999
        )
    )
    with connect() as conn:
        if existente is None:
            conn.execute(
                """
                INSERT INTO tesouro_dias (
                    data, receitas, deducoes, estornos, despesas, movimentos_json,
                    saldo_total, saldo_json, saldo_rank, saldo_consultado_em,
                    saldo_fonte, atualizado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dia.isoformat(),
                    totais["receita"],
                    totais["deducao"],
                    totais["estorno"],
                    totais["despesa"],
                    json.dumps(por_conta, ensure_ascii=False),
                    saldo_total,
                    json.dumps(saldos, ensure_ascii=False) if saldos else None,
                    rank if saldos else None,
                    agora.isoformat(timespec="seconds") if saldos else None,
                    FONTE_SALDO_CALCULO if saldos else None,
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
                   SET saldo_total = ?, saldo_json = ?, saldo_rank = ?,
                       saldo_consultado_em = ?, saldo_fonte = ?
                 WHERE data = ?
                """,
                (
                    saldo_total,
                    json.dumps(saldos, ensure_ascii=False),
                    rank,
                    agora.isoformat(timespec="seconds"),
                    FONTE_SALDO_CALCULO,
                    dia.isoformat(),
                ),
            )


# ------------------------------------------------------------------
# Consulta
# ------------------------------------------------------------------


def _modo() -> str:
    from .bb_extrato import get_modo

    return get_modo()


def _formatar_hora_bb(h: int, m: int, s: int = 0) -> str:
    if s:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{h:02d}:{m:02d}"


def _hora_bb_campo_numerico(valor: Any) -> Optional[str]:
    if valor is None:
        return None
    digitos = re.sub(r"\D", "", str(valor))
    if not digitos or int(digitos) <= 0:
        return None
    digitos = digitos.zfill(6)[-6:]
    h, m, s = int(digitos[0:2]), int(digitos[2:4]), int(digitos[4:6])
    if h >= 24 or m >= 60 or s >= 60:
        return None
    return _formatar_hora_bb(h, m, s)


def _hora_bb_complemento(texto: str) -> Optional[str]:
    """Horário costuma vir no complemento (ex.: Pix: ``23/10 01:57 documento nome``)."""
    if not texto:
        return None
    pad = f" {texto.strip()} "
    m = re.search(r"\d{1,2}/\d{1,2}\s+(\d{1,2}):(\d{2})(?::(\d{2}))?", pad)
    if not m:
        m = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)", pad)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    sec = int(m.group(3)) if m.group(3) else 0
    if h >= 24 or mi >= 60 or sec >= 60:
        return None
    return _formatar_hora_bb(h, mi, sec)


def _extrair_hora_lancamento(item: dict) -> Optional[str]:
    for campo in ("horaLancamento", "horaMovimento", "horarioLancamento"):
        hora = _hora_bb_campo_numerico(item.get(campo))
        if hora:
            return hora
    comp = str(item.get("textoInformacaoComplementar") or "").strip()
    return _hora_bb_complemento(comp)


def _normalizar_lancamento(item: dict, conta: dict, categoria: str) -> dict:
    data_l = _data_bb(item.get("dataLancamento"))
    valor = abs(float(parse_number(item.get("valorLancamento")) or 0.0))
    sinal = str(item.get("indicadorSinalLancamento") or "").strip().upper()
    contra = _num_conta(item.get("numeroContaContrapartida"))
    hora = _extrair_hora_lancamento(item)
    return {
        "data": data_l.isoformat() if data_l else None,
        "data_exibicao": data_l.strftime("%d/%m/%Y") if data_l else "—",
        "hora": hora,
        "hora_exibicao": hora or "—",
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
    interna_liquida = 0.0
    lancamentos: list[dict] = []
    saldo_cc_fim: Optional[float] = None
    sa = ra = None
    sd_fim: Optional[float] = None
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
        if tipo == "SD" and data_l <= dia:
            sd_fim = _valor_assinado(item)
            continue

        if _eh_saldo(item):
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
        if categoria == "interna":
            interna_liquida += _valor_assinado(item)
        lancamentos.append(_normalizar_lancamento(item, conta, categoria))

    if ra is None:
        ra = 0.0
    ra_fim = round(ra + aplic_posterior, 2)
    if sd_fim is not None:
        total = round(sd_fim, 2)
        cc_fim = round(sd_fim - ra_fim, 2)
    else:
        cc_fim = round(saldo_cc_fim if saldo_cc_fim is not None else (sa or 0.0), 2)
        total = round(cc_fim + ra_fim, 2)
    saldo = {
        "saldo_cc": cc_fim,
        "invest_resgate_auto": ra_fim,
        "invest_resgate_auto_atual": ra,
        "saldo_atual_cc": sa,
        "ajuste_posterior": round(aplic_posterior, 2),
        "movimento_posterior": movimento_posterior,
        "total": total,
    }
    return {
        "totais": {k: round(v, 2) for k, v in totais.items()},
        "interna_liquida": round(interna_liquida, 2),
        "lancamentos": lancamentos,
        "saldo": saldo,
    }


def consultar_dia(dia: date, *, hoje: Optional[date] = None, agora: Optional[datetime] = None) -> dict:
    hoje = hoje or date.today()
    agora = agora or datetime.now()
    reg = _ler_dia(dia)
    if reg and reg.get("status") in _STATUS_IMUTAVEL and reg.get("snapshot"):
        return _resposta_do_snapshot(reg, dia, hoje=hoje, agora=agora)
    if dia < hoje:
        return _garantir_fechamento_local(dia, hoje=hoje, agora=agora)
    return _consultar_dia_api(dia, hoje=hoje, agora=agora)


def _atualizar_snapshot(dia: date, dados: dict, agora: datetime) -> None:
    init_db()
    snap = _snapshot_de_resposta(dados)
    with connect() as conn:
        conn.execute(
            """
            UPDATE tesouro_dias
               SET snapshot_json = ?, atualizado_em = ?
             WHERE data = ?
            """,
            (json.dumps(snap, ensure_ascii=False), agora.isoformat(timespec="seconds"), dia.isoformat()),
        )


def reconsultar_dia(dia: date, *, hoje: Optional[date] = None, agora: Optional[datetime] = None) -> dict:
    """Nova consulta à API em dia fechado ou anterior (substitui fluxo e snapshot local)."""
    hoje = hoje or date.today()
    agora = agora or datetime.now()
    if dia > hoje:
        raise ValueError("Não é possível reconsultar data futura.")
    dados = _consultar_dia_api(dia, hoje=hoje, agora=agora, forcar=True)
    reg = _ler_dia(dia) or {}
    if reg.get("status") in _STATUS_IMUTAVEL:
        dados["imutavel"] = True
        dados["status"] = reg["status"]
        dados["fechado_em"] = reg.get("fechado_em")
        dados["conferido_em"] = reg.get("conferido_em")
        dados["conferido_por"] = reg.get("conferido_por")
    aviso_reconsulta = (
        "Reconsulta à API autorizada com sua senha: lançamentos, saldos reconstruídos "
        "e totais locais foram atualizados."
    )
    if dados.get("erros"):
        prefixo = f"Falha em {len(dados['erros'])} conta(s) — nada foi gravado."
        dados["aviso"] = f"{prefixo} {dados.get('aviso') or ''}".strip()
    else:
        if reg.get("status") in _STATUS_IMUTAVEL and dados.get("resumo"):
            _atualizar_snapshot(dia, dados, agora)
        dados["aviso"] = f"{dados.get('aviso') or ''} {aviso_reconsulta}".strip()
    dados["reconsulta_api"] = True
    return dados


def _consultar_dia_api(
    dia: date,
    *,
    hoje: Optional[date] = None,
    agora: Optional[datetime] = None,
    forcar: bool = False,
) -> dict:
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
        "fechamento": info_fechamento(dia, hoje=hoje, agora=agora),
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

    if not forcar:
        reg_hoje = _ler_dia(dia)
        if reg_hoje and reg_hoje.get("status") in _STATUS_IMUTAVEL and reg_hoje.get("snapshot"):
            return _resposta_do_snapshot(reg_hoje, dia, hoje=hoje, agora=agora)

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
                "interna_liquida": proc["interna_liquida"],
                "qtd_lancamentos": len(proc["lancamentos"]),
            }
        )

    totais_lanc = _totais_de_lancamentos(lancamentos)
    for chave in CATEGORIAS:
        totais[chave] = totais_lanc.get(chave, totais[chave])
    totais = {k: round(v, 2) for k, v in totais.items()}
    por_conta = {
        c["conta"]: {**c["totais"], "interna_liquida": c["interna_liquida"]}
        for c in contas_saida
        if "erro" not in c
    }
    rank = _rank_saldo(dia, hoje)
    if not erros:
        _gravar_dia(dia, totais, por_conta, saldos, agora, rank=rank, forcar=forcar)

    for c in contas_saida:
        if "erro" not in c:
            c["saldo"] = saldos.get(c["conta"])

    manual = manual_do_dia(dia)
    for conta in CONTAS_CAIXA:
        m = manual[conta["conta"]]
        contas_saida.append(
            {
                **conta,
                "totais": {**{k: 0.0 for k in CATEGORIAS}, **{k: m["totais"][k] for k in ("receita", "deducao", "despesa")}},
                "interna_liquida": 0.0,
                "valores": m["valores"],
                "saldo": m["saldo"],
                "atualizado_em": m["atualizado_em"],
                "atualizado_por": m["atualizado_por"],
                "qtd_lancamentos": 0,
            }
        )

    lancamentos.sort(
        key=lambda r: (r["data"] or "", r.get("hora") or "", r["conta"], r["sinal"], -r["valor"])
    )
    base.update(
        {
            "contas": contas_saida,
            "lancamentos": lancamentos,
            "erros": erros,
            "resumo": montar_resumo(dia, totais_api=totais, hoje=hoje, por_conta=por_conta),
            "rendimento_contas": rendimento_por_conta(dia, por_conta, hoje=hoje, manual=manual),
            "status": STATUS_ABERTO,
            "imutavel": False,
        }
    )
    if erros:
        base["aviso"] = f"Falha em {len(erros)} conta(s) — o dia não foi gravado. Tente de novo."
    elif not erros:
        if forcar:
            if dia < hoje:
                reg_pos = _ler_dia(dia)
                if not reg_pos or reg_pos.get("status") not in _STATUS_IMUTAVEL:
                    fechar_dia(dia, base, agora=agora)
        else:
            hora_fim = int(os.environ.get("TESOURO_HORA_FECHAMENTO") or HORA_FECHAMENTO)
            if dia == hoje and agora.hour >= hora_fim:
                fechar_dia(dia, base, agora=agora)
                reg = _ler_dia(dia)
                if reg and reg.get("status") in _STATUS_IMUTAVEL:
                    return _resposta_do_snapshot(reg, dia, hoje=hoje, agora=agora)
    return base


_CHAVES_FLUXO_BB = ("receita", "deducao", "estorno", "despesa")


def _totais_de_por_conta(por_conta: dict) -> dict[str, float]:
    soma = {k: 0.0 for k in _CHAVES_FLUXO_BB}
    for mov in por_conta.values():
        if not isinstance(mov, dict):
            continue
        for k in _CHAVES_FLUXO_BB:
            soma[k] += float(mov.get(k) or 0.0)
    return {k: round(v, 2) for k, v in soma.items()}


def _totais_de_lancamentos(lancamentos: list[dict]) -> dict[str, float]:
    soma = {k: 0.0 for k in CATEGORIAS}
    for row in lancamentos:
        cat = row.get("categoria")
        if cat in soma:
            soma[cat] += float(row.get("valor") or 0.0)
    return {k: round(v, 2) for k, v in soma.items()}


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


def _soma_saldos_manuais(manual: dict[str, dict]) -> float:
    return round(sum(float(m["saldo"]["total"]) for m in manual.values() if m.get("saldo")), 2)


def montar_resumo(
    dia: date,
    *,
    totais_api: Optional[dict] = None,
    hoje: Optional[date] = None,
    por_conta: Optional[dict] = None,
) -> dict:
    """Saldos gravados (reconstruídos) + fluxo do dia (BB + Caixa) + rendimento."""
    hoje = hoje or date.today()
    registro = _ler_dia(dia) or {}
    anterior_reg = _ler_dia(dia_util_anterior(dia)) or {}
    snap_resumo = (
        (registro.get("snapshot") or {}).get("resumo")
        if registro.get("status") in _STATUS_IMUTAVEL
        else None
    )
    if por_conta is None:
        por_conta = registro.get("movimentos") or {}
        if not por_conta and registro.get("snapshot"):
            por_conta = registro["snapshot"].get("por_conta") or {}
    fluxo_contas = _totais_de_por_conta(por_conta) if por_conta else {}

    def _fluxo_campo(sing: str, coluna: str) -> float:
        if totais_api is not None:
            return float(totais_api.get(sing) or 0.0)
        if snap_resumo is not None and totais_api is None:
            plural = {"receita": "receitas", "deducao": "deducoes", "estorno": "estornos", "despesa": "despesas"}[sing]
            return float(snap_resumo.get(plural) or 0.0)
        if por_conta:
            return float(fluxo_contas.get(sing, 0.0))
        return float(registro.get(coluna) or 0.0)

    manual = manual_do_dia(dia)
    manual_ant = manual_do_dia(dia_util_anterior(dia))
    totais = {
        "receitas": _fluxo_campo("receita", "receitas"),
        "deducoes": _fluxo_campo("deducao", "deducoes"),
        "estornos": _fluxo_campo("estorno", "estornos"),
        "despesas": _fluxo_campo("despesa", "despesas"),
    }
    for m in manual.values():
        totais["receitas"] += m["totais"]["receita"]
        totais["deducoes"] += m["totais"]["deducao"]
        totais["despesas"] += m["totais"]["despesa"]
    fluxo = _fluxo_liquido(totais)

    saldo_final_bb = registro.get("saldo_total") if registro.get("saldos") else None
    saldo_ant_bb = anterior_reg.get("saldo_total") if anterior_reg.get("saldos") else None
    extra_final = _soma_saldos_manuais(manual)
    extra_ant = _soma_saldos_manuais(manual_ant)
    saldo_final = round(float(saldo_final_bb) + extra_final, 2) if saldo_final_bb is not None else None
    saldo_anterior = round(float(saldo_ant_bb) + extra_ant, 2) if saldo_ant_bb is not None else None

    qual_atual = _qualidade(registro.get("saldo_rank") if registro.get("saldos") else None)
    qual_ant = _qualidade(anterior_reg.get("saldo_rank") if anterior_reg.get("saldos") else None)

    rendimento = None
    situacao = "sem_saldo_anterior" if saldo_anterior is None else "sem_saldo"
    mesma_consulta = (
        saldo_final is not None
        and saldo_anterior is not None
        and str(registro.get("saldo_consultado_em") or "")[:10]
        == str(anterior_reg.get("saldo_consultado_em") or "")[:10]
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

    saida = {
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
        "saldo_data": dia.isoformat() if saldo_final_bb is not None else None,
        "saldo_anterior_data": dia_util_anterior(dia).isoformat() if saldo_ant_bb is not None else None,
        "saldo_consultado_em": registro.get("saldo_consultado_em"),
        "saldo_anterior_consultado_em": anterior_reg.get("saldo_consultado_em"),
    }
    if snap_resumo is not None and totais_api is None:
        saida["status_dia"] = registro["status"]
        saida["fechado_em"] = registro.get("fechado_em")
        saida["conferido_em"] = registro.get("conferido_em")
    return saida


def rendimento_por_conta(
    dia: date,
    por_conta: dict,
    *,
    hoje: Optional[date] = None,
    manual: Optional[dict] = None,
    manual_anterior: Optional[dict] = None,
) -> dict:
    """Rendimento(conta) = saldo final − saldo anterior − fluxo da conta.

    Por conta a transferência interna conta (o ICMS sai da 79.488-0 e entra na
    73.015-7); no total do Tesouro elas se anulam. Aplicação/resgate não entra:
    só troca CC por fundo dentro da mesma conta. Contas da Caixa usam os
    valores digitados e só rendem quando o saldo foi digitado nos dois dias.
    """
    hoje = hoje or date.today()
    dia_ant = dia_util_anterior(dia)
    atual = saldo_vigente(dia)
    anterior = saldo_vigente(dia_ant)
    manual = manual if manual is not None else manual_do_dia(dia)
    manual_anterior = manual_anterior if manual_anterior is not None else manual_do_dia(dia_ant)
    calculavel = bool(
        atual
        and anterior
        and not atual["repetido"]
        and anterior["data"] == dia_ant.isoformat()
    )
    linhas = []
    for conta in [*CONTAS_TESOURO, *CONTAS_CAIXA]:
        if conta.get("manual"):
            mov = manual[conta["conta"]]["totais"]
            s_atual = manual[conta["conta"]]["saldo"]
            s_ant = manual_anterior[conta["conta"]]["saldo"]
            si = s_ant["total"] if s_ant else None
            sf = s_atual["total"] if s_atual else None
            calcula_conta = bool(
                s_atual and s_ant and not s_atual["repetido"] and s_ant["data"] == dia_ant.isoformat()
            )
        else:
            mov = por_conta.get(conta["conta"]) or {}
            si = ((anterior or {}).get("saldos") or {}).get(conta["conta"], {}).get("total")
            sf = ((atual or {}).get("saldos") or {}).get(conta["conta"], {}).get("total")
            calcula_conta = calculavel
        receita = round(float(mov.get("receita") or 0.0), 2)
        deducao = round(float(mov.get("deducao") or 0.0), 2)
        estorno = round(float(mov.get("estorno") or 0.0), 2)
        entradas = round(receita - deducao + estorno, 2)
        saidas = round(float(mov.get("despesa") or 0.0), 2)
        interna = round(float(mov.get("interna_liquida") or 0.0), 2)
        rendimento = taxa = None
        if calcula_conta and si is not None and sf is not None:
            rendimento = round(float(sf) - float(si) - (entradas - saidas + interna), 2)
            taxa = round(rendimento / float(si) * 100, 4) if si else None
        linhas.append(
            {
                **conta,
                "saldo_anterior": si,
                "receita": receita,
                "deducao": deducao,
                "estorno": estorno,
                "entradas": entradas,
                "saidas": saidas,
                "interna_liquida": interna,
                "saldo_sem_rendimento": None if si is None else round(float(si) + entradas - saidas + interna, 2),
                "saldo_final": sf,
                "rendimento": rendimento,
                "taxa_dia": taxa,
            }
        )

    def soma(chave: str) -> Optional[float]:
        valores = [l[chave] for l in linhas if l[chave] is not None]
        return round(sum(valores), 2) if valores else None

    total = {
        chave: soma(chave)
        for chave in (
            "saldo_anterior", "receita", "deducao", "estorno", "entradas", "saidas",
            "interna_liquida", "saldo_sem_rendimento", "saldo_final", "rendimento",
        )
    }
    total["taxa_dia"] = (
        round(total["rendimento"] / total["saldo_anterior"] * 100, 4)
        if total["rendimento"] is not None and total["saldo_anterior"]
        else None
    )
    return {
        "calculavel": calculavel,
        "dia_em_andamento": dia >= hoje,
        "data_anterior": anterior["data"] if anterior else None,
        "contas": linhas,
        "total": total,
    }


def consultar_rendimento(dia: date, *, hoje: Optional[date] = None) -> dict:
    """Rendimento do dia (aba Rendimento). Dia fechado já consultado sai do banco local."""
    hoje = hoje or date.today()
    if dia_imutavel(dia):
        reg = _ler_dia(dia) or {}
        return _resposta_do_snapshot(reg, dia, hoje=hoje, agora=datetime.now())
    registro = _ler_dia(dia) or {}
    movimentos = registro.get("movimentos") or {}
    gravado = bool(movimentos) and all("interna_liquida" in (m or {}) for m in movimentos.values())
    if dia >= hoje or not gravado:
        dados = _consultar_dia_api(dia, hoje=hoje)
        return {
            "data": dados["data"],
            "data_anterior": dados["data_anterior"],
            "aviso": dados.get("aviso"),
            "erros": dados.get("erros", []),
            "resumo": dados.get("resumo"),
            "rendimento_contas": dados.get("rendimento_contas"),
            "fechamento": dados.get("fechamento") or info_fechamento(dia, hoje=hoje),
        }
    return {
        "data": dia.isoformat(),
        "data_anterior": dia_util_anterior(dia).isoformat(),
        "aviso": None,
        "erros": [],
        "resumo": montar_resumo(dia, hoje=hoje),
        "rendimento_contas": rendimento_por_conta(dia, movimentos, hoje=hoje),
        "fechamento": info_fechamento(dia, hoje=hoje),
    }


HORARIO_CAPTURA = (7, 20)  # consulta o dia corrente de 30 em 30 min nesse intervalo
HORA_FECHAMENTO = HORARIO_CAPTURA[1]


def info_fechamento(dia: date, *, hoje: Optional[date] = None, agora: Optional[datetime] = None) -> dict:
    """Aviso de dia em aberto (sem travar edição/consulta)."""
    hoje = hoje or date.today()
    agora = agora or datetime.now()
    hora = int(os.environ.get("TESOURO_HORA_FECHAMENTO") or HORA_FECHAMENTO)
    dia_corrente = dia == hoje
    return {
        "hora_fechamento": hora,
        "dia_corrente": dia_corrente,
        "antes_do_fechamento": dia_corrente and agora.hour < hora,
        "mensagem": (
            "Este é o dia corrente. Saldo, rendimento e totais podem mudar ao longo do dia "
            f"conforme novos lançamentos e consultas à API. O fechamento do saldo é às {hora:02d}h "
            "(última captura automática antes desse horário)."
            if dia_corrente
            else None
        ),
    }


def capturar_saldo_do_dia(*, hoje: Optional[date] = None) -> Optional[dict]:
    """Consulta o dia corrente; a última captura do dia fica como saldo de fechamento."""
    hoje = hoje or date.today()
    if hoje.weekday() >= 5 or _modo() != "producao":
        return None
    return consultar_dia(hoje, hoje=hoje)


def iniciar_captura_automatica() -> None:
    """Thread que grava o saldo da conta ao longo do dia útil."""
    import threading
    import time

    if (os.environ.get("TESOURO_CAPTURA_AUTO") or "1").strip() in {"0", "false", "nao", "não"}:
        return

    def laco() -> None:
        while True:
            agora = datetime.now()
            if HORARIO_CAPTURA[0] <= agora.hour < HORARIO_CAPTURA[1]:
                try:
                    capturar_saldo_do_dia()
                except Exception:  # noqa: BLE001 — nova tentativa no próximo ciclo
                    pass
            elif agora.hour >= HORA_FECHAMENTO and agora.weekday() < 5:
                try:
                    hoje = date.today()
                    if not dia_imutavel(hoje):
                        capturar_saldo_do_dia()
                except Exception:  # noqa: BLE001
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
    hoje_hist = date.today()
    for row in rows:
        dia = date.fromisoformat(row["data"])
        if dia < hoje_hist and not dia_imutavel(dia):
            _garantir_fechamento_local(dia, hoje=hoje_hist, agora=datetime.now())
        resumo = montar_resumo(dia)
        reg = _ler_dia(dia) or {}
        linhas.append(
            {
                "data": dia.isoformat(),
                **resumo,
                "status_dia": reg.get("status") or STATUS_ABERTO,
                "conferido_em": reg.get("conferido_em"),
            }
        )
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
                    if l.get("rendimento") is not None and l.get("situacao_rendimento") == "ok"
                ),
                2,
            ),
        },
    }
