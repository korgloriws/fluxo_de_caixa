"""Classificação e saldo do módulo Tesouro (lançamentos reais da API em 15/12/2026)."""

from __future__ import annotations

import json
from datetime import date, datetime

import pytest

from app import bb_client, tesouro
from app.repository import connect


def _l(data: str, codigo: int, hist: str, valor: float, sinal: str, comp: str = "", contra: str = "0", ag: int = 0, tipo: str = "1") -> dict:
    return {
        "indicadorTipoLancamento": tipo,
        "dataLancamento": int(data),
        "codigoHistorico": codigo,
        "textoDescricaoSubHistorico": hist,
        "valorLancamento": valor,
        "indicadorSinalLancamento": sinal,
        "textoInformacaoComplementar": comp,
        "numeroContaContrapartida": contra.zfill(20),
        "codigoAgenciaContrapartida": ag,
    }


CONTA_73015 = {"conta": "73015", "exibicao": "73.015-7", "nome": "Tesouro Livre"}

EXTRATO_73015 = [
    _l("14122026", 0, "SALDO ANTERIOR", 0.0, "C"),
    _l("15122026", 870, "Transferência recebida", 34024483.88, "C", "PM CONTAGEM -ICS", "79488", 1633),
    _l("15122026", 669, "Devolução", 8549.44, "C"),
    _l("15122026", 617, "Recebimento de guias", 524034.50, "C"),
    _l("15122026", 976, "Concessionária Serviço", 66868.90, "C"),
    _l("15122026", 976, "Tributo Munic Valor Total", 509284.37, "C"),
    _l("15122026", 976, "TED Transf.Eletr.Disponív", 41905.57, "C"),
    _l("15122026", 976, "Tributo Munic Valor Total", 72817.08, "C"),
    _l("15122026", 976, "Tributo Munic Valor Total", 361938.76, "C"),
    _l("15122026", 976, "Tributo Munic Valor Total", 42868.56, "C"),
    _l("15122026", 976, "Demais Arrecadações", 185309.25, "C"),
    _l("15122026", 470, "Transferência enviada", 549832.35, "D", "FUNDO M EDUCACAO - FEB", "68521", 1633),
    _l("15122026", 470, "Transferência enviada", 4508.00, "D", "FUNDO MUNICIPAL DE INCEN", "2206", 5679),
    _l("15122026", 393, "TED Transf.Eletr.Disponiv", 382965.00, "D"),
    _l("15122026", 490, "Pagamento a Fornecedores", 2877731.25, "D"),
    _l("15122026", 393, "TED Transf.Eletr.Disponiv", 370698.31, "D"),
    _l("15122026", 490, "Pagamento a Fornecedores", 1719470.18, "D"),
    _l("15122026", 490, "Pagamento a Fornecedores", 339634.41, "D"),
    _l("15122026", 490, "Pagamento a Fornecedores", 464426.63, "D"),
    _l("15122026", 109, "Pagamento de Boleto", 574.86, "D"),
    _l("15122026", 109, "Pagamento de Boleto", 1025.56, "D"),
    _l("15122026", 109, "Pagamento de Boleto", 68.17, "D"),
    _l("15122026", 109, "Pagamento de Boleto", 68.17, "D"),
    _l("15122026", 345, " BB RF Sim SD Diferenciad", 29127057.42, "D", "BB RF Simples SD Diferenciado", "99738345"),
    _l("15122026", 999, "S A L D O", 0.0, "C"),
    _l("16122026", 855, "BB RF Sim SD Diferenciad", 1000.00, "C", "BB RF Simples SD Diferenciado"),
    _l("16122026", 490, "Pagamento a Fornecedores", 1000.00, "D"),
    _l("16122026", 0, "Saldo Atual", 500.0, "C", tipo="SA"),
    _l("16122026", 0, "Invest. Resgate Autom", 116786779.82, "C", tipo="RA"),
]


def test_hora_lancamento_pix_no_complemento():
    item = _l(
        "23102026",
        821,
        "Pix - Recebido",
        90.0,
        "C",
        "23/10 01:57 93492239293 VICTOR LOPES",
    )
    norm = tesouro._normalizar_lancamento(item, CONTA_73015, "receita")
    assert norm["hora"] == "01:57"
    assert norm["hora_exibicao"] == "01:57"


def test_hora_lancamento_sem_complemento():
    item = _l("15122026", 617, "Recebimento de guias", 100.0, "C")
    norm = tesouro._normalizar_lancamento(item, CONTA_73015, "receita")
    assert norm["hora"] is None
    assert norm["hora_exibicao"] == "—"


def test_classificacao_73015_bate_com_planilha_calculo():
    proc = tesouro._processar_conta(CONTA_73015, EXTRATO_73015, date(2026, 12, 15), date(2026, 12, 15))
    t = proc["totais"]
    assert t["receita"] == 1805026.99
    assert t["despesa"] == 6711002.89
    assert t["estorno"] == 8549.44
    assert t["interna"] == 34024483.88
    assert t["aplicacao"] == 29127057.42


def test_saldo_desfaz_resgate_posterior():
    proc = tesouro._processar_conta(CONTA_73015, EXTRATO_73015, date(2026, 12, 15), date(2026, 12, 15))
    s = proc["saldo"]
    # Resgate de 1.000 no dia 16 tirou do fundo: no fim do 15 havia 1.000 a mais.
    assert s["invest_resgate_auto"] == 116787779.82
    assert s["saldo_cc"] == 0.0
    assert s["total"] == 116787779.82


def test_saldo_usa_saldo_disponivel():
    # Pela manhã a linha "S A L D O" já traz o fundo embutido; não pode somar de novo.
    linhas = [
        _l("18122026", 0, "Saldo do dia", 0.0, "C"),
        _l("21122026", 617, "Recebimento de guias", 939441.11, "C"),
        _l("21122026", 999, "S A L D O", 92793840.82, "C"),
        _l("21122026", 0, "Invest. Resgate Autom", 91854399.71, "C", tipo="RA"),
        _l("21122026", 0, "Saldo Disponivel", 92793840.82, "C", tipo="SD"),
    ]
    hoje = date(2026, 12, 21)
    s = tesouro._processar_conta(CONTA_73015, linhas, hoje, hoje)["saldo"]
    assert s["total"] == 92793840.82
    assert s["saldo_cc"] == 939441.11
    assert s["invest_resgate_auto"] == 91854399.71


def test_icms_daf_e_transferencia_para_centralizadora():
    conta = {"conta": "79488", "exibicao": "79.488-0", "nome": "ICMS"}
    linhas = [
        _l("15122026", 350, "RECEBIMENTO DE ICMS", 34071206.18, "C"),
        _l("15122026", 350, "RECEBIMENTO DE ICMS", 8459398.66, "C"),
        _l("15122026", 470, "Transferência enviada", 34024483.88, "D", "PREF MUN DE CONTAGEM", "73015", 1633),
        _l("15122026", 350, "COTA DAF-DEBITO", 6814241.23, "D"),
        _l("15122026", 350, "COTA DAF-DEBITO", 1691879.73, "D"),
        _l("15122026", 999, "S A L D O", 0.0, "C"),
        _l("15122026", 0, "Saldo Atual", 0.0, "C", tipo="SA"),
    ]
    proc = tesouro._processar_conta(conta, linhas, date(2026, 12, 15), date(2026, 12, 15))
    t = proc["totais"]
    assert round(t["receita"] - t["deducao"], 2) == 34024483.88
    assert t["interna"] == 34024483.88
    assert t["despesa"] == 0.0
    assert proc["saldo"]["total"] == 0.0


def test_fpm_deducao_fundeb_e_pasep_nao_sao_despesa():
    """18/12: FPM com 'Dedução FUNDEB'/'Dedução PASEP' e repasse à 73015-7."""
    conta = {"conta": "105203", "exibicao": "105203-9", "nome": "FPM"}
    linhas = [
        _l("18122026", 952, "FPE/FPM", 3479045.33, "C"),
        _l("18122026", 952, "Cota Lei Complem.198/23", 13188.86, "C"),
        _l("18122026", 470, "Transferência enviada", 2750000.00, "D", "PREF MUN DE CONTAGEM", "73015", 1633),
        _l("18122026", 350, "Dedução FUNDEB", 741601.46, "D"),
        _l("18122026", 350, "Dedução PASEP", 37080.07, "D"),
    ]
    proc = tesouro._processar_conta(conta, linhas, date(2026, 12, 18), date(2026, 12, 18))
    t = proc["totais"]
    assert t["despesa"] == 0.0
    assert t["deducao"] == round(741601.46 + 37080.07, 2)
    assert t["interna"] == 2750000.00


ZERO = {"receita": 0.0, "deducao": 0.0, "estorno": 0.0, "despesa": 0.0}


def _gravar(
    dia: date,
    saldo: float | None,
    consultado: datetime,
    totais: dict = ZERO,
    *,
    rank: int | None = 1,
) -> None:
    saldos = None if saldo is None else {"73015": {"total": saldo}}
    tesouro._gravar_dia(dia, totais, {}, saldos, consultado, rank=rank)


def test_montar_resumo_usa_soma_por_conta_quando_coluna_despesa_esta_zerada(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    por = {
        "79488": {"receita": 5_000_000.0, "deducao": 1_000_000.0, "estorno": 0.0, "despesa": 0.0},
        "73015": {"receita": 0.0, "deducao": 0.0, "estorno": 0.0, "despesa": 3_500_000.0},
    }
    tesouro._gravar_dia(
        date(2026, 12, 22),
        {"receita": 5_000_000.0, "deducao": 1_000_000.0, "estorno": 0.0, "despesa": 0.0},
        por,
        None,
        datetime(2026, 12, 22, 10, 0),
    )
    # Coluna despesas gravada errada (0); movimentos por conta têm a saída na 73.015-7.
    r = tesouro.montar_resumo(date(2026, 12, 22), hoje=date(2026, 12, 22))
    assert r["despesas"] == 3_500_000.0
    assert r["receitas"] == 5_000_000.0


def test_rendimento_entre_saldos_da_conta(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    _gravar(date(2026, 12, 17), 100_000_000.0, datetime(2026, 12, 18, 9, 0))
    fluxo = {"receita": 2_000_000.0, "deducao": 400_000.0, "estorno": 0.0, "despesa": 1_000_000.0}
    _gravar(date(2026, 12, 18), 100_630_000.0, datetime(2026, 12, 21, 9, 0), fluxo)

    r = tesouro.montar_resumo(date(2026, 12, 18), hoje=date(2026, 12, 21))
    assert r["receita_liquida"] == 1_600_000.0
    assert r["saldo_final"] == 100_630_000.0
    assert r["rendimento"] == 30_000.0
    assert r["situacao_rendimento"] == "ok"


def test_ultima_consulta_do_dia_substitui_a_anterior(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    _gravar(date(2026, 12, 17), 100.0, datetime(2026, 12, 17, 9, 0), rank=999)
    _gravar(date(2026, 12, 17), 250.0, datetime(2026, 12, 17, 19, 30), rank=999)
    assert tesouro.saldo_vigente(date(2026, 12, 17))["total"] == 250.0


def test_consulta_posterior_nao_troca_o_saldo_do_dia(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    _gravar(date(2026, 12, 17), 100.0, datetime(2026, 12, 17, 19, 30))
    _gravar(date(2026, 12, 17), None, datetime(2026, 12, 21, 9, 0))
    assert tesouro.saldo_vigente(date(2026, 12, 17))["total"] == 100.0


def test_rendimento_por_conta_considera_transferencia_interna(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    tesouro._gravar_dia(
        date(2026, 12, 17), ZERO, {},
        {"79488": {"total": 0.0}, "73015": {"total": 1_000_000.0}},
        datetime(2026, 12, 18, 9, 0),
        rank=1,
    )
    # ICMS: entra 500 mil na 79.488-0, deduz 100 mil e repassa 400 mil para a 73.015-7.
    por_conta = {
        "79488": {"receita": 500_000.0, "deducao": 100_000.0, "estorno": 0.0, "despesa": 0.0, "interna_liquida": -400_000.0},
        "73015": {"receita": 0.0, "deducao": 0.0, "estorno": 0.0, "despesa": 50_000.0, "interna_liquida": 400_000.0},
    }
    tesouro._gravar_dia(
        date(2026, 12, 18), ZERO, por_conta,
        {"79488": {"total": 0.0}, "73015": {"total": 1_350_300.0}},
        datetime(2026, 12, 21, 9, 0),
        rank=1,
    )
    rc = tesouro.rendimento_por_conta(date(2026, 12, 18), por_conta, hoje=date(2026, 12, 21))
    por = {c["conta"]: c for c in rc["contas"]}
    assert rc["calculavel"] is True
    assert por["79488"]["rendimento"] == 0.0
    assert por["73015"]["rendimento"] == 300.0
    assert por["73015"]["taxa_dia"] == 0.03
    assert rc["total"]["rendimento"] == 300.0
    assert rc["total"]["interna_liquida"] == 0.0

    def nao_chamar_api(*_a, **_k):
        raise AssertionError("dia fechado já gravado não deve consultar a API")

    monkeypatch.setattr(tesouro, "consultar_dia", nao_chamar_api)
    dados = tesouro.consultar_rendimento(date(2026, 12, 18), hoje=date(2026, 12, 21))
    assert dados["rendimento_contas"]["total"]["rendimento"] == 300.0
    assert dados["resumo"]["saldo_final"] == 1_350_300.0


def test_conta_caixa_digitada_entra_no_saldo_e_no_rendimento(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    caixa = "574432072"
    _gravar(date(2026, 12, 17), 1_000.0, datetime(2026, 12, 17, 19, 0))
    _gravar(date(2026, 12, 18), 1_000.0, datetime(2026, 12, 18, 19, 0))
    tesouro.salvar_manual(date(2026, 12, 17), caixa, {"saldo_cc": "0,00", "aplicado": "500.000,00"})
    tesouro.salvar_manual(
        date(2026, 12, 18), caixa,
        {"receita": "20.000,00", "despesa": "5.000,00", "saldo_cc": "", "aplicado": "515.150,00"},
        usuario="mateus",
    )

    m = tesouro.manual_do_dia(date(2026, 12, 18))[caixa]
    assert m["valores"]["saldo_cc"] is None
    assert m["saldo"]["total"] == 515_150.0
    assert m["atualizado_por"] == "mateus"

    r = tesouro.montar_resumo(date(2026, 12, 18), hoje=date(2026, 12, 21))
    assert r["receitas"] == 20_000.0
    assert r["despesas"] == 5_000.0
    assert r["saldo_anterior"] == 501_000.0
    assert r["saldo_final"] == 516_150.0
    # Caixa: 515.150 − 500.000 − (20.000 − 5.000) = 150; BB sem variação.
    assert r["rendimento"] == 150.0


def test_conta_caixa_sem_saldo_no_dia_repete_e_nao_rende(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    caixa = "574432057"
    tesouro.salvar_manual(date(2026, 12, 17), caixa, {"aplicado": "100,00"})
    m = tesouro.manual_do_dia(date(2026, 12, 18))[caixa]
    assert m["saldo"]["total"] == 100.0
    assert m["saldo"]["repetido"] is True
    rc = tesouro.rendimento_por_conta(date(2026, 12, 18), {}, hoje=date(2026, 12, 21))
    linha = next(c for c in rc["contas"] if c["conta"] == caixa)
    assert linha["rendimento"] is None


def test_caixa_pode_salvar_em_dia_fechado(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    dia = date(2026, 12, 18)
    tesouro._gravar_dia(dia, ZERO, {}, {"73015": {"total": 1.0}}, datetime(2026, 12, 21, 9, 0), rank=1)
    dados = {
        "contas": [{"conta": "73015", "exibicao": "x", "nome": "BB", "totais": ZERO, "interna_liquida": 0.0}],
        "lancamentos": [],
        "resumo": tesouro.montar_resumo(dia),
        "rendimento_contas": tesouro.rendimento_por_conta(dia, {}),
    }
    tesouro.fechar_dia(dia, dados, agora=datetime(2026, 12, 21, 20, 5))
    caixa = "574432072"
    tesouro.salvar_manual(dia, caixa, {"aplicado": "123.456,78"}, usuario="tes")
    m = tesouro.manual_do_dia(dia)[caixa]
    assert m["saldo"]["total"] == 123_456.78
    reg = tesouro._ler_dia(dia)
    resp = tesouro._resposta_do_snapshot(reg, dia, hoje=date(2026, 12, 22), agora=datetime(2026, 12, 22, 10, 0))
    linha = next(c for c in resp["contas"] if c["conta"] == caixa)
    assert linha["saldo"]["total"] == 123_456.78
    assert resp["resumo"]["saldo_final"] is not None


def test_caixa_nao_salva_em_dia_conferido(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    dia = date(2026, 12, 18)
    tesouro._gravar_dia(dia, ZERO, {}, None, datetime(2026, 12, 18, 10, 0))
    with connect() as conn:
        conn.execute(
            "UPDATE tesouro_dias SET status = ?, snapshot_json = ? WHERE data = ?",
            (tesouro.STATUS_CONFERIDO, "{}", dia.isoformat()),
        )
    with pytest.raises(ValueError, match="conferido"):
        tesouro.salvar_manual(dia, "574432072", {"aplicado": "1,00"})


def test_so_contas_da_caixa_aceitam_digitacao(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    with pytest.raises(ValueError):
        tesouro.salvar_manual(date(2026, 12, 18), "73015", {"receita": "1,00"})


def test_dia_sem_saldo_gravado_nao_inventa_card(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    _gravar(date(2026, 12, 17), 100.0, datetime(2026, 12, 18, 9, 0))
    tesouro._gravar_dia(
        date(2026, 12, 18),
        {"receita": 0.0, "deducao": 0.0, "estorno": 0.0, "despesa": 0.0},
        {},
        None,
        datetime(2026, 12, 21, 9, 0),
    )
    r = tesouro.montar_resumo(date(2026, 12, 18), hoje=date(2026, 12, 21))
    assert r["saldo_final"] is None
    assert r["saldo_anterior"] == 100.0
    assert r["rendimento"] is None
    assert r["situacao_rendimento"] == "sem_saldo"


def test_reconsultar_chama_api_com_forcar(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    visto = {}

    def api_fake(dia, **kwargs):
        visto["forcar"] = kwargs.get("forcar")
        return {
            "data": dia.isoformat(),
            "erros": [],
            "resumo": {"despesas": 1.0},
            "contas": [],
            "lancamentos": [],
        }

    monkeypatch.setattr(tesouro, "_consultar_dia_api", api_fake)
    r = tesouro.reconsultar_dia(date(2026, 12, 18), hoje=date(2026, 12, 22))
    assert visto["forcar"] is True
    assert r["reconsulta_api"] is True


def test_gravar_dia_forcar_atualiza_movimentos_em_dia_fechado(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    dia = date(2026, 12, 18)
    por_velho = {"73015": {"receita": 0.0, "deducao": 0.0, "estorno": 0.0, "despesa": 0.0, "interna_liquida": 0.0}}
    tesouro._gravar_dia(dia, ZERO, por_velho, None, datetime(2026, 12, 18, 10, 0))
    with connect() as conn:
        conn.execute(
            "UPDATE tesouro_dias SET status = ? WHERE data = ?",
            (tesouro.STATUS_FECHADO, dia.isoformat()),
        )
    por_novo = {"73015": {"receita": 0.0, "deducao": 0.0, "estorno": 0.0, "despesa": 99.0, "interna_liquida": 0.0}}
    tesouro._gravar_dia(
        dia,
        {"receita": 0.0, "deducao": 0.0, "estorno": 0.0, "despesa": 99.0},
        por_novo,
        None,
        datetime(2026, 12, 22, 11, 0),
        forcar=True,
    )
    reg = tesouro._ler_dia(dia)
    assert reg["despesas"] == 99.0
    assert reg["movimentos"]["73015"]["despesa"] == 99.0


def test_dia_passado_fecha_local_sem_api(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    por = {
        "73015": {
            "receita": 100.0,
            "deducao": 0.0,
            "estorno": 0.0,
            "despesa": 0.0,
            "interna_liquida": 0.0,
        }
    }
    tesouro._gravar_dia(date(2026, 12, 18), {"receita": 100.0, "deducao": 0.0, "estorno": 0.0, "despesa": 0.0}, por, None, datetime(2026, 12, 18, 15, 0))
    with connect() as conn:
        conn.execute(
            "UPDATE tesouro_dias SET saldo_total=1000, saldo_json=?, saldo_fonte=?, saldo_consultado_em=? WHERE data=?",
            (
                json.dumps({"73015": {"total": 1000.0, "saldo_cc": 0.0, "invest_resgate_auto": 1000.0}}),
                tesouro.FONTE_SALDO_CONTA,
                "2026-12-18T19:50:00",
                "2026-12-18",
            ),
        )

    def boom(*_a, **_k):
        raise AssertionError("dia passado não deve chamar a API")

    monkeypatch.setattr(bb_client, "buscar_extrato", boom)
    r = tesouro.consultar_dia(date(2026, 12, 18), hoje=date(2026, 12, 22))
    assert r["imutavel"] is True
    assert r["status"] == tesouro.STATUS_FECHADO


def test_conferir_congela_e_impede_nova_consulta_mudar(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    chamada = {"n": 0}

    def api_fake(dia, **kwargs):
        chamada["n"] += 1
        saldo = 1000.0 if chamada["n"] == 1 else 9999.0
        conta = {
            "conta": "73015",
            "exibicao": "73.015-7",
            "nome": "TL",
            "totais": {"receita": 10.0, "deducao": 0.0, "estorno": 0.0, "despesa": 0.0, "interna": 0.0, "aplicacao": 0.0},
            "interna_liquida": 0.0,
            "saldo": {"saldo_cc": saldo, "invest_resgate_auto": 0.0, "total": saldo},
            "qtd_lancamentos": 0,
        }
        resumo = {
            "receitas": 10.0,
            "deducoes": 0.0,
            "receita_liquida": 10.0,
            "estornos": 0.0,
            "despesas": 0.0,
            "fluxo_liquido": 10.0,
            "saldo_anterior": None,
            "saldo_final": saldo,
            "rendimento": None,
            "situacao_rendimento": "sem_saldo_anterior",
            "qualidade_saldo": "parcial",
            "qualidade_saldo_anterior": "indisponivel",
        }
        return {
            "data": dia.isoformat(),
            "data_anterior": tesouro.dia_util_anterior(dia).isoformat(),
            "contas": [conta],
            "lancamentos": [],
            "erros": [],
            "resumo": resumo,
            "rendimento_contas": {"contas": [], "total": {}},
            "status": tesouro.STATUS_ABERTO,
            "imutavel": False,
        }

    monkeypatch.setattr(tesouro, "_consultar_dia_api", api_fake)
    tesouro._gravar_dia(date(2026, 12, 18), ZERO, {}, None, datetime(2026, 12, 18, 10, 0))
    tesouro.conferir_dia(date(2026, 12, 18), usuario="tes", hoje=date(2026, 12, 22))
    r = tesouro.consultar_dia(date(2026, 12, 18), hoje=date(2026, 12, 22))
    assert r["imutavel"] is True
    assert r["status"] == tesouro.STATUS_CONFERIDO
    assert r["resumo"]["saldo_final"] == 1000.0
    assert chamada["n"] == 1


def test_aviso_fechamento_so_no_dia_corrente():
    hoje = date(2026, 12, 22)
    aberto = tesouro.info_fechamento(hoje, hoje=hoje, agora=datetime(2026, 12, 22, 10, 0))
    assert aberto["hora_fechamento"] == 20
    assert aberto["dia_corrente"] is True
    assert aberto["antes_do_fechamento"] is True
    assert "20h" in aberto["mensagem"]
    fechado = tesouro.info_fechamento(date(2026, 12, 18), hoje=hoje)
    assert fechado["mensagem"] is None


def test_dia_util_anterior_pula_fim_de_semana():
    assert tesouro.dia_util_anterior(date(2026, 12, 21)) == date(2026, 12, 18)
    assert tesouro.dia_util_anterior(date(2026, 12, 16)) == date(2026, 12, 15)
