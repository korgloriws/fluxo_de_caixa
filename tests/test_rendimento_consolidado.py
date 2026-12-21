"""Casos da planilha FUNDEB_Conciliacao (26/11–07/12/2026)."""

from __future__ import annotations

from datetime import date

from app.rendimentos import (
    FUNDO_CP,
    FUNDO_SD,
    calcular_rendimento,
    componentes_consolidado,
    extrair_snapshot_extrato,
    saldo_consolidado,
)


def _snap(dia: date, cc: float, sd: float, cp: float, auto: float | None = None) -> dict:
    return {
        "data": dia,
        "saldo_cc": cc,
        "invest_resgate_auto": auto if auto is not None else sd,
        "saldo_total": 0.0,
        "fundos": {
            FUNDO_SD: sd,
            FUNDO_CP: cp,
        },
    }


# Extratos aba da planilha FUNDEB_Conciliacao.xlsx
EXTRATOS = {
    date(2026, 11, 26): _snap(date(2026, 11, 26), 0.0, 27187136.63, 1256154.62),
    date(2026, 11, 27): _snap(date(2026, 11, 27), -201125.65, 27213509.60, 1256639.79),
    date(2026, 11, 30): _snap(date(2026, 11, 30), 3531652.05, 27041544.97, 1257121.28),
    date(2026, 12, 1): _snap(date(2026, 12, 1), 5868192.44, 66339.79, 0.0),
    date(2026, 12, 2): _snap(
        date(2026, 12, 2), 0.0, 66369.85, 5819078.94, auto=5885448.79
    ),
    date(2026, 12, 3): _snap(date(2026, 12, 3), 0.0, 66400.69, 5842452.77, auto=5908853.46),
    date(2026, 12, 4): _snap(date(2026, 12, 4), 0.0, 5911785.56, 15573.20, auto=5927358.76),
    date(2026, 12, 7): _snap(date(2026, 12, 7), 0.0, 5944264.27, 0.0),
}

CONSOLIDADOS = {
    date(2026, 11, 26): 28443291.25,
    date(2026, 11, 27): 28269023.74,
    date(2026, 11, 30): 31830318.30,
    date(2026, 12, 1): 5934532.23,
    date(2026, 12, 2): 5885448.79,
    date(2026, 12, 3): 5908853.46,
    date(2026, 12, 4): 5927358.76,
    date(2026, 12, 7): 5944264.27,
}

# Receitas/despesas na data do fluxo (sem deslocar D).
FLUXOS = {
    date(2026, 11, 27): {"r": 0.0, "d": 201125.65},
    date(2026, 11, 30): {"r": 3531652.05, "d": 31790838.23},
    date(2026, 12, 1): {"r": 5868192.44, "d": 77990.55},
    date(2026, 12, 2): {"r": 0.0, "d": 0.0},
    date(2026, 12, 3): {"r": 0.0, "d": 0.0},
    date(2026, 12, 4): {"r": 0.0, "d": 0.0},
    date(2026, 12, 7): {"r": 0.0, "d": 0.0},
}

RESIDUOS = {
    date(2026, 11, 27): 26858.14,
    date(2026, 11, 30): 29642.51,
    date(2026, 12, 1): 26859.72,
    date(2026, 12, 2): 28907.11,
    date(2026, 12, 3): 23404.67,
    date(2026, 12, 4): 18505.30,
    date(2026, 12, 7): 16905.51,
}


def test_saldo_consolidado_bate_com_planilha():
    for dia, esperado in CONSOLIDADOS.items():
        obtido = saldo_consolidado(EXTRATOS[dia])
        assert obtido == esperado, f"{dia}: {obtido} != {esperado}"


def test_componentes_nao_duplicam_cp_quando_auto_e_soma():
    comp = componentes_consolidado(EXTRATOS[date(2026, 12, 2)])
    assert comp["fundo_sd"] == 66369.85
    assert comp["fundo_cp"] == 5819078.94
    assert comp["consolidado"] == 5885448.79


def test_serie_residuos_com_despesa_na_data_do_fluxo():
    """D permanece no dia do CSV; SF econômico absorve o que o PDF ainda não debitou."""
    dias = sorted(EXTRATOS)
    si_econ = None
    for i in range(1, len(dias)):
        ant = dias[i - 1]
        atu = dias[i]
        fluxo = FLUXOS[atu]
        calc = calcular_rendimento(
            EXTRATOS[ant],
            EXTRATOS[atu],
            creditos=fluxo["r"],
            despesas=fluxo["d"],
            saldo_anterior_economico=si_econ,
        )
        si_econ = float(calc["saldo_final"])
        assert calc["despesas"] == fluxo["d"], f"{atu}: D deslocada"
        assert calc["residuo"] == RESIDUOS[atu], (
            f"{ant}->{atu}: residuo {calc['residuo']} != {RESIDUOS[atu]} "
            f"(D={calc['despesas']}, ajuste={calc.get('ajuste_despesa')})"
        )
        assert calc["pendente"] is False
        assert calc["rendimento_total"] == RESIDUOS[atu]


def test_27_limpo_com_despesa_no_extrato():
    calc27 = calcular_rendimento(
        EXTRATOS[date(2026, 11, 26)],
        EXTRATOS[date(2026, 11, 27)],
        creditos=0.0,
        despesas=201125.65,
    )
    assert calc27["pendente"] is False
    assert calc27["ajuste_despesa"] == 0.0
    assert calc27["despesas"] == 201125.65
    assert calc27["rendimento_total"] == 26858.14


def test_receita_sem_eco_no_extrato_vira_saldo_economico_zero():
    """IPVA no livro com consolidado igual → RF=0 (não rende negativo)."""
    base = EXTRATOS[date(2026, 12, 3)]
    mesmo = dict(base)
    mesmo["data"] = date(2026, 12, 4)
    # Força o mesmo consolidado (sem eco da receita no extrato).
    mesmo["saldo_cc"] = base["saldo_cc"]
    mesmo["invest_resgate_auto"] = base["invest_resgate_auto"]
    mesmo["fundos"] = dict(base["fundos"])
    calc = calcular_rendimento(
        base,
        mesmo,
        creditos=21416.01,
        despesas=0.0,
    )
    assert calc["creditos"] == 21416.01
    assert calc["ajuste_receita"] == 21416.01
    assert calc["residuo"] == 0.0
    assert calc["rendimento_total"] == 0.0
    assert calc["pendente"] is False


def test_nao_aceita_rendimento_negativo_quando_r_maior_que_variacao():
    """Receita refletida no extrato, mas maior que a alta → não lança negativo."""
    ant = _snap(date(2026, 12, 8), 0.0, 1000.0, 0.0)
    atu = _snap(date(2026, 12, 9), 0.0, 1050.0, 0.0)
    calc = calcular_rendimento(
        ant,
        atu,
        creditos=80.0,
        despesas=0.0,
    )
    # Melhor encaixe usa R=80 (distância 30) em vez de R=0 (distância 50).
    assert calc["ajuste_receita"] == 0.0
    assert calc["residuo"] == -30.0
    assert calc["pendente"] is True
    assert calc["rendimento_total"] is None


def test_30_mantem_despesa_no_dia_e_ajusta_saldo():
    calc30 = calcular_rendimento(
        EXTRATOS[date(2026, 11, 27)],
        EXTRATOS[date(2026, 11, 30)],
        creditos=3531652.05,
        despesas=31790838.23,
    )
    assert calc30["despesas"] == 31790838.23
    assert calc30["ajuste_despesa"] == 31790838.23
    assert calc30["saldo_final"] == round(31830318.30 - 31790838.23, 2)
    assert calc30["residuo"] == 29642.51
    assert calc30["pendente"] is False
    assert calc30["rendimento_total"] == 29642.51


def test_01_usa_saldo_economico_do_30():
    calc30 = calcular_rendimento(
        EXTRATOS[date(2026, 11, 27)],
        EXTRATOS[date(2026, 11, 30)],
        creditos=3531652.05,
        despesas=31790838.23,
    )
    calc01 = calcular_rendimento(
        EXTRATOS[date(2026, 11, 30)],
        EXTRATOS[date(2026, 12, 1)],
        creditos=5868192.44,
        despesas=77990.55,
        saldo_anterior_economico=calc30["saldo_final"],
    )
    assert calc01["despesas"] == 77990.55
    assert calc01["ajuste_despesa"] == 77990.55
    assert calc01["residuo"] == 26859.72
    assert calc01["pendente"] is False


def test_dias_sem_movimento_sao_rendimento_limpo():
    # Encadeia a partir do 01 econômico para chegar no 02.
    calc30 = calcular_rendimento(
        EXTRATOS[date(2026, 11, 27)],
        EXTRATOS[date(2026, 11, 30)],
        creditos=3531652.05,
        despesas=31790838.23,
    )
    calc01 = calcular_rendimento(
        EXTRATOS[date(2026, 11, 30)],
        EXTRATOS[date(2026, 12, 1)],
        creditos=5868192.44,
        despesas=77990.55,
        saldo_anterior_economico=calc30["saldo_final"],
    )
    calc02 = calcular_rendimento(
        EXTRATOS[date(2026, 12, 1)],
        EXTRATOS[date(2026, 12, 2)],
        creditos=0.0,
        despesas=0.0,
        saldo_anterior_economico=calc01["saldo_final"],
    )
    assert calc02["rendimento_total"] == 28907.11

    si = calc02["saldo_final"]
    for ant, atu, esperado in [
        (date(2026, 12, 2), date(2026, 12, 3), 23404.67),
        (date(2026, 12, 3), date(2026, 12, 4), 18505.30),
        (date(2026, 12, 4), date(2026, 12, 7), 16905.51),
    ]:
        calc = calcular_rendimento(
            EXTRATOS[ant],
            EXTRATOS[atu],
            creditos=0.0,
            despesas=0.0,
            saldo_anterior_economico=si,
        )
        assert calc["pendente"] is False
        assert calc["rendimento_total"] == esperado
        si = calc["saldo_final"]


def test_deriva_cc_quando_falta_linha_00000999():
    """Caso 01/12: Saldo BB − fundos = CC."""
    linhas = [
        "Invest.Resgate Autom. 66.339,79 C",
        "Saldo 5.934.532,23 C",
        "Saldo de fundos de investimento",
        "BB RF SD Diferenciado 66.339,79",
    ]
    snap = extrair_snapshot_extrato(linhas)
    assert snap is not None
    assert snap["saldo_cc"] == 5868192.44
    assert snap["invest_resgate_auto"] == 66339.79
    assert saldo_consolidado(snap) == 5934532.23


def test_nao_inventa_cc_quando_saldo_bb_omite_cp():
    linhas = [
        "Invest.Resgate Autom. 27.187.136,63 C",
        "Saldo 27.187.136,63 C",
        "Saldo de fundos de investimento",
        "BB RF SD Diferenciado 27.187.136,63",
        "BB RF CP Automatico 1.256.154,62",
    ]
    snap = extrair_snapshot_extrato(linhas)
    assert snap is not None
    assert float(snap["saldo_cc"]) == 0.0


def test_saldo_atual_vira_cc_quando_sem_00000999():
    """18–24/11: crédito parado na CC (SaldoAtual) entrava como rendimento fantasma."""
    linhas = [
        "SaldoAtual 1.061.858,80 C",
        "Invest.Resgate Autom. 26.059.426,20 C",
        "Saldo 27.121.285,00 C",
        "Saldo de fundos de investimento",
        "BB RF SD Diferenciado 26.059.426,20",
        "BB RF CP Automatico 1.255.185,22",
    ]
    snap = extrair_snapshot_extrato(linhas)
    assert snap is not None
    assert snap["saldo_cc"] == 1061858.80
    assert saldo_consolidado(snap) == round(1061858.80 + 26059426.20 + 1255185.22, 2)


def test_cc_por_saldo_menos_auto_sem_saldo_atual():
    linhas = [
        "Invest.Resgate Autom. 26.059.426,20 C",
        "Saldo 27.121.285,00 C",
        "Saldo de fundos de investimento",
        "BB RF SD Diferenciado 26.059.426,20",
        "BB RF CP Automatico 1.255.185,22",
    ]
    snap = extrair_snapshot_extrato(linhas)
    assert snap is not None
    assert snap["saldo_cc"] == 1061858.80


def test_credito_ja_na_cc_nao_infla_saldo_economico():
    """Mesmo valor na CC e no livro → não soma R de novo (evita fantasma no sweep)."""
    ant = _snap(date(2026, 11, 24), 1061858.80, 26059426.20, 1255185.22)
    atu = _snap(date(2026, 11, 25), 0.0, 27158819.19, 1255671.04)
    # Intervalo limpo 24→25 (sem repetir o crédito já estacionado na CC do dia 24).
    calc = calcular_rendimento(ant, atu, creditos=0.0, despesas=0.0)
    assert calc["rendimento_total"] == 38020.01
    assert calc["pendente"] is False

    # Se o livro repetir o crédito no dia do saldo flat com CC, não inflar SF_econ.
    calc_flat = calcular_rendimento(
        ant,
        dict(ant, data=date(2026, 11, 24)),
        creditos=1061858.80,
        despesas=0.0,
    )
    assert calc_flat["ajuste_receita"] == 0.0
    assert calc_flat["saldo_final"] == saldo_consolidado(ant)
