"""Classificação e saldo do módulo Tesouro (lançamentos reais da API em 15/12/2026)."""

from __future__ import annotations

from datetime import date, datetime

from app import tesouro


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


def _gravar(dia: date, saldo: float, consultado: datetime, totais: dict) -> None:
    tesouro._gravar_dia(
        dia,
        totais,
        {},
        {"73015": {"total": saldo}},
        tesouro._rank_saldo(dia, consultado.date()),
        consultado,
    )


def test_rendimento_entre_fechamentos_de_dias_diferentes(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    zero = {"receita": 0.0, "deducao": 0.0, "estorno": 0.0, "despesa": 0.0}
    _gravar(date(2026, 12, 17), 100_000_000.0, datetime(2026, 12, 18, 7, 30), zero)
    fluxo = {"receita": 2_000_000.0, "deducao": 400_000.0, "estorno": 0.0, "despesa": 1_000_000.0}
    _gravar(date(2026, 12, 18), 100_630_000.0, datetime(2026, 12, 21, 7, 30), fluxo)

    r = tesouro.montar_resumo(date(2026, 12, 18))
    assert r["receita_liquida"] == 1_600_000.0
    assert r["rendimento"] == 30_000.0
    assert r["situacao_rendimento"] == "ok"


def test_sem_rendimento_quando_saldos_saem_da_mesma_consulta(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    zero = {"receita": 0.0, "deducao": 0.0, "estorno": 0.0, "despesa": 0.0}
    mesma = datetime(2026, 12, 21, 9, 0)
    _gravar(date(2026, 12, 17), 100_000_000.0, mesma, zero)
    _gravar(date(2026, 12, 18), 100_000_000.0, mesma, zero)
    r = tesouro.montar_resumo(date(2026, 12, 18))
    assert r["rendimento"] is None
    assert r["situacao_rendimento"] == "mesma_consulta"


def test_fechamento_melhor_nao_e_sobrescrito(tmp_path, monkeypatch):
    monkeypatch.setattr("app.repository.get_db_path", lambda: str(tmp_path / "t.db"))
    zero = {"receita": 0.0, "deducao": 0.0, "estorno": 0.0, "despesa": 0.0}
    _gravar(date(2026, 12, 17), 100.0, datetime(2026, 12, 18, 7, 0), zero)
    _gravar(date(2026, 12, 17), 999.0, datetime(2026, 12, 21, 9, 0), zero)
    assert tesouro._ler_dia(date(2026, 12, 17))["saldo_total"] == 100.0


def test_dia_util_anterior_pula_fim_de_semana():
    assert tesouro.dia_util_anterior(date(2026, 12, 21)) == date(2026, 12, 18)
    assert tesouro.dia_util_anterior(date(2026, 12, 16)) == date(2026, 12, 15)
