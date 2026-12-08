"""Casos da planilha FUNDEB_Conciliacao (26/11–07/12/2026)."""

from __future__ import annotations

from datetime import date

from app.rendimentos import (
    FUNDO_CP,
    FUNDO_SD,
    calcular_rendimento,
    componentes_consolidado,
    escolher_despesas_refletidas,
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

# Receitas/despesas novas por data do extrato atual (intervalo aberto no anterior).
FLUXOS = {
    date(2026, 11, 27): {"r": 0.0, "d": 201125.65},
    date(2026, 11, 30): {"r": 3531652.05, "d": 31790838.23},
    date(2026, 12, 1): {"r": 5868192.44, "d": 77990.55},
    date(2026, 12, 2): {"r": 0.0, "d": 0.0},
    date(2026, 12, 3): {"r": 0.0, "d": 0.0},
    date(2026, 12, 4): {"r": 0.0, "d": 0.0},
    date(2026, 12, 7): {"r": 0.0, "d": 0.0},
}

# Resíduos da aba Conciliacao (com hipóteses de deslocamento temporal).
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
    # 02/12: Invest. Resgate Autom. = SD + CP
    comp = componentes_consolidado(EXTRATOS[date(2026, 12, 2)])
    assert comp["fundo_sd"] == 66369.85
    assert comp["fundo_cp"] == 5819078.94
    assert comp["consolidado"] == 5885448.79


def test_serie_residuos_planilha_com_carry():
    dias = sorted(EXTRATOS)
    carregadas = 0.0
    for i in range(1, len(dias)):
        ant = dias[i - 1]
        atu = dias[i]
        fluxo = FLUXOS[atu]
        calc = calcular_rendimento(
            EXTRATOS[ant],
            EXTRATOS[atu],
            creditos=fluxo["r"],
            despesas=fluxo["d"],
            despesas_carregadas=carregadas,
        )
        carregadas = float(calc["despesas_pendentes"])
        assert calc["residuo"] == RESIDUOS[atu], (
            f"{ant}->{atu}: residuo {calc['residuo']} != {RESIDUOS[atu]} "
            f"(D={calc['despesas']}, pend={calc['despesas_pendentes']})"
        )


def test_27_limpo_e_30_pendente():
    calc27 = calcular_rendimento(
        EXTRATOS[date(2026, 11, 26)],
        EXTRATOS[date(2026, 11, 27)],
        creditos=0.0,
        despesas=201125.65,
    )
    assert calc27["pendente"] is False
    assert calc27["rendimento_total"] == 26858.14

    calc30 = calcular_rendimento(
        EXTRATOS[date(2026, 11, 27)],
        EXTRATOS[date(2026, 11, 30)],
        creditos=3531652.05,
        despesas=31790838.23,
    )
    assert calc30["pendente"] is True
    assert calc30["rendimento_total"] is None
    assert calc30["residuo"] == 29642.51
    assert calc30["despesas_pendentes"] == 31790838.23


def test_01_consome_carry_do_30_e_carrega_csv_do_01():
    escolha = escolher_despesas_refletidas(
        CONSOLIDADOS[date(2026, 11, 30)],
        CONSOLIDADOS[date(2026, 12, 1)],
        5868192.44,
        despesas_novas=77990.55,
        despesas_carregadas=31790838.23,
    )
    assert escolha["despesas_usadas"] == 31790838.23
    assert escolha["despesas_pendentes"] == 77990.55

    calc = calcular_rendimento(
        EXTRATOS[date(2026, 11, 30)],
        EXTRATOS[date(2026, 12, 1)],
        creditos=5868192.44,
        despesas=77990.55,
        despesas_carregadas=31790838.23,
    )
    assert calc["residuo"] == 26859.72
    assert calc["pendente"] is True
    assert calc["despesas_pendentes"] == 77990.55


def test_dias_sem_movimento_sao_rendimento_limpo():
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
        )
        assert calc["pendente"] is False
        assert calc["rendimento_total"] == esperado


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
    # Saldo BB omite CP → diferença negativa → CC permanece 0.
    assert float(snap["saldo_cc"]) == 0.0
