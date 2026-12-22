"""Novas tentativas quando o gateway do BB responde 502/503/504."""

from __future__ import annotations

import pytest

from app import bb_client

HTML_502 = "<html><head><title>502 Bad Gateway</title></head><body>openresty</body></html>"


def _pagina():
    return bb_client.consultar_pagina(
        token="t",
        app_key="k",
        agencia="1633",
        conta="73015",
        data_inicio="22122026",
        data_fim="22122026",
        pagina=1,
        page_size=50,
        ssl_context=None,
        base_url="https://api.bb",
        path_tpl="/extratos/{agencia}/{conta}",
    )


def test_tenta_de_novo_apos_502(monkeypatch):
    respostas = [(502, HTML_502), (502, HTML_502), (200, {"listaLancamento": []})]
    chamadas = []

    def falso(*_a, **_k):
        chamadas.append(1)
        return respostas[len(chamadas) - 1]

    monkeypatch.setattr(bb_client, "_http_json", falso)
    monkeypatch.setattr(bb_client.time, "sleep", lambda _s: None)
    resp = _pagina()
    assert resp.status == 200
    assert len(chamadas) == 3


def test_desiste_com_mensagem_clara(monkeypatch):
    monkeypatch.setattr(bb_client, "_http_json", lambda *_a, **_k: (502, HTML_502))
    monkeypatch.setattr(bb_client.time, "sleep", lambda _s: None)
    with pytest.raises(bb_client.BbClientError) as exc:
        _pagina()
    assert "instável" in str(exc.value)
    assert "<html>" not in str(exc.value)


def test_falha_de_rede_tambem_tenta_de_novo(monkeypatch):
    chamadas = []

    def falso(*_a, **_k):
        chamadas.append(1)
        if len(chamadas) == 1:
            raise bb_client.BbClientError("Falha de rede")
        return 200, {"listaLancamento": []}

    monkeypatch.setattr(bb_client, "_http_json", falso)
    monkeypatch.setattr(bb_client.time, "sleep", lambda _s: None)
    assert _pagina().status == 200
    assert len(chamadas) == 2
