/* Módulo Tesouro — fluxo diário das contas do Tesouro (API Extratos BB). */
(() => {
  const $ = (sel) => document.querySelector(sel);
  const estado = { dados: null };

  const moeda = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
  const fmt = (v) => (v === null || v === undefined ? '—' : moeda.format(Number(v)));

  const SITUACOES = {
    ok: ['Conferido', 'bb-badge--c'],
    estimado: ['Estimado', ''],
    parcial: ['Saldo parcial', ''],
    conferir: ['Conferir', 'bb-badge--d'],
    sem_saldo_anterior: ['Sem saldo anterior', ''],
    sem_saldo: ['Sem saldo', ''],
    mesma_consulta: ['Saldos da mesma consulta', ''],
  };
  const QUALIDADE = {
    fechamento: 'consultado no dia útil seguinte',
    estimado: 'estimado (consulta posterior)',
    parcial: 'parcial (consulta no próprio dia)',
    indisponivel: 'ainda não gravado',
  };
  const CLASSE_CATEGORIA = {
    receita: 'bb-badge--c',
    estorno: 'bb-badge--c',
    despesa: 'bb-badge--d',
    deducao: 'bb-badge--d',
  };

  function escapeHtml(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function notificar(texto, tipo = 'info') {
    const box = $('#notificacoes');
    if (!box) return;
    const el = document.createElement('div');
    el.className = `notificacao notificacao--${tipo}`;
    el.textContent = texto;
    box.appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  async function getJson(url) {
    const resp = await fetch(window.withRoot ? window.withRoot(url) : url);
    if (!resp.ok) {
      let detalhe = `HTTP ${resp.status}`;
      try {
        detalhe = (await resp.json()).detail || detalhe;
      } catch (_) { /* resposta sem JSON */ }
      throw new Error(detalhe);
    }
    return resp.json();
  }

  function dataBr(iso) {
    if (!iso) return '—';
    const [a, m, d] = iso.split('-');
    return `${d}/${m}/${a}`;
  }

  function horaBr(iso) {
    if (!iso) return '';
    const [dia, hora] = iso.split('T');
    return `${dataBr(dia)} ${String(hora || '').slice(0, 5)}`;
  }

  function moverDiaUtil(iso, passo) {
    const d = new Date(`${iso}T12:00:00`);
    do {
      d.setDate(d.getDate() + passo);
    } while (d.getDay() === 0 || d.getDay() === 6);
    return d.toISOString().slice(0, 10);
  }

  function badgeSituacao(situacao) {
    const [rotulo, classe] = SITUACOES[situacao] || [situacao || '—', ''];
    return `<span class="bb-badge ${classe}">${escapeHtml(rotulo)}</span>`;
  }

  function renderAviso(dados) {
    const el = $('#tes-aviso');
    const partes = [];
    if (dados.aviso) partes.push(`<span>${escapeHtml(dados.aviso)}</span>`);
    (dados.erros || []).forEach((e) => partes.push(`<small>${escapeHtml(e.conta)}: ${escapeHtml(e.erro)}</small>`));
    if (!partes.length) {
      el.hidden = true;
      return;
    }
    el.hidden = false;
    el.className = `bb-aviso ${dados.erros?.length || dados.modo !== 'producao' ? 'bb-aviso--erro bb-aviso--sandbox' : 'bb-aviso--prod'}`;
    el.innerHTML = `<strong>Atenção</strong>${partes.join('')}`;
  }

  function renderResumo(r) {
    const vazio = !r;
    $('#tes-saldo-anterior').textContent = vazio ? '—' : fmt(r.saldo_anterior);
    $('#tes-saldo-anterior-info').textContent = vazio ? '' : QUALIDADE[r.qualidade_saldo_anterior] || '';
    $('#tes-receita').textContent = vazio ? '—' : fmt(r.receita_liquida);
    $('#tes-receita-info').textContent = vazio
      ? ''
      : `bruta ${fmt(r.receitas)} − deduções ${fmt(r.deducoes)}`;
    $('#tes-despesa').textContent = vazio ? '—' : fmt(r.despesas);
    $('#tes-despesa-info').textContent = vazio || !r.estornos ? '' : `estornos ${fmt(r.estornos)}`;
    $('#tes-saldo-final').textContent = vazio ? '—' : fmt(r.saldo_final);
    $('#tes-saldo-final-info').textContent = vazio
      ? ''
      : `${QUALIDADE[r.qualidade_saldo] || ''}${r.saldo_esperado !== null ? ` · esperado ${fmt(r.saldo_esperado)}` : ''}`;
    const rend = $('#tes-rendimento');
    rend.textContent = vazio ? '—' : fmt(r.rendimento);
    rend.style.color = !vazio && r.rendimento !== null && r.rendimento < 0 ? 'var(--vermelho)' : '';
    $('#tes-rendimento-info').innerHTML = vazio ? '' : badgeSituacao(r.situacao_rendimento);
  }

  function liquidoPorConta(lancamentos, conta, categoria) {
    return lancamentos
      .filter((l) => l.conta === conta && l.categoria === categoria)
      .reduce((s, l) => s + (l.sinal === 'D' ? -l.valor : l.valor), 0);
  }

  function renderContas(dados) {
    const corpo = $('#tes-corpo-contas');
    const lanc = dados.lancamentos || [];
    if (!dados.contas?.length) {
      corpo.innerHTML = '<tr><td colspan="9" class="bb-vazio">Sem dados.</td></tr>';
      $('#tes-rodape-contas').innerHTML = '';
      return;
    }
    const soma = { receita: 0, deducao: 0, despesa: 0, interna: 0, aplicacao: 0, cc: 0, ra: 0, total: 0 };
    corpo.innerHTML = dados.contas
      .map((c) => {
        if (c.erro) {
          return `<tr><td><strong>${escapeHtml(c.exibicao)}</strong><br><small>${escapeHtml(c.nome)}</small></td>
            <td colspan="8" class="bb-valor-d">${escapeHtml(c.erro)}</td></tr>`;
        }
        const t = c.totais || {};
        const s = c.saldo || {};
        const interna = liquidoPorConta(lanc, c.conta, 'interna');
        const aplic = liquidoPorConta(lanc, c.conta, 'aplicacao');
        soma.receita += t.receita || 0;
        soma.deducao += t.deducao || 0;
        soma.despesa += t.despesa || 0;
        soma.interna += interna;
        soma.aplicacao += aplic;
        soma.cc += s.saldo_cc || 0;
        soma.ra += s.invest_resgate_auto || 0;
        soma.total += s.total || 0;
        return `<tr>
          <td><strong>${escapeHtml(c.exibicao)}</strong><br><small>${escapeHtml(c.nome)}</small></td>
          <td class="num bb-valor-c">${t.receita ? fmt(t.receita) : '—'}</td>
          <td class="num bb-valor-d">${t.deducao ? fmt(t.deducao) : '—'}</td>
          <td class="num bb-valor-d">${t.despesa ? fmt(t.despesa) : '—'}</td>
          <td class="num">${interna ? fmt(interna) : '—'}</td>
          <td class="num">${aplic ? fmt(aplic) : '—'}</td>
          <td class="num">${fmt(s.saldo_cc)}</td>
          <td class="num" title="Aplicado atual: ${fmt(s.invest_resgate_auto_atual)}">${fmt(s.invest_resgate_auto)}</td>
          <td class="num"><strong>${fmt(s.total)}</strong></td>
        </tr>`;
      })
      .join('');
    $('#tes-rodape-contas').innerHTML = `<tr class="tes-total">
      <td>Total Tesouro</td>
      <td class="num">${fmt(soma.receita)}</td>
      <td class="num">${fmt(soma.deducao)}</td>
      <td class="num">${fmt(soma.despesa)}</td>
      <td class="num">${fmt(soma.interna)}</td>
      <td class="num">${fmt(soma.aplicacao)}</td>
      <td class="num">${fmt(soma.cc)}</td>
      <td class="num">${fmt(soma.ra)}</td>
      <td class="num">${fmt(soma.total)}</td>
    </tr>`;
  }

  function preencherContas(contas) {
    const sel = $('#tes-conta');
    const atual = sel.value;
    sel.innerHTML = '<option value="">Todas as contas</option>';
    (contas || []).forEach((c) => {
      const opt = document.createElement('option');
      opt.value = c.conta;
      opt.textContent = `${c.exibicao} · ${c.nome}`;
      sel.appendChild(opt);
    });
    const categorias = $('#tes-categoria');
    if (!categorias.dataset.pronto && estado.dados?.categorias) {
      Object.entries(estado.dados.categorias).forEach(([chave, rotulo]) => {
        const opt = document.createElement('option');
        opt.value = chave;
        opt.textContent = rotulo;
        categorias.appendChild(opt);
      });
      categorias.dataset.pronto = '1';
    }
    if (atual) sel.value = atual;
  }

  function renderLancamentos() {
    const corpo = $('#tes-corpo-lanc');
    const conta = $('#tes-conta').value;
    const categoria = $('#tes-categoria').value;
    const lista = (estado.dados?.lancamentos || []).filter((l) => {
      if (conta && l.conta !== conta) return false;
      if (!categoria) return ['receita', 'deducao', 'estorno', 'despesa'].includes(l.categoria);
      if (categoria === 'todas') return true;
      return l.categoria === categoria;
    });
    if (!lista.length) {
      corpo.innerHTML = '<tr><td colspan="6" class="bb-vazio">Nenhum lançamento com estes filtros.</td></tr>';
      return;
    }
    corpo.innerHTML = lista
      .map(
        (l) => `<tr>
        <td class="bb-td-data">${escapeHtml(l.data_exibicao)}</td>
        <td>${escapeHtml(l.conta_exibicao)}</td>
        <td><span class="bb-badge ${CLASSE_CATEGORIA[l.categoria] || ''}">${escapeHtml(l.categoria_rotulo)}</span></td>
        <td class="num ${l.sinal === 'D' ? 'bb-valor-d' : 'bb-valor-c'}">${l.sinal === 'D' ? '−' : ''}${escapeHtml(l.valor_exibicao)}</td>
        <td class="bb-td-hist">${escapeHtml(l.historico)}</td>
        <td class="bb-col-comp bb-comp" title="${escapeHtml(l.complemento)}">${escapeHtml(l.complemento || l.contrapartida || '—')}</td>
      </tr>`
      )
      .join('');
  }

  async function consultarDia() {
    const dia = $('#tes-data').value;
    if (!dia) return;
    const barra = $('#barra-carregando');
    barra?.classList.add('ativo');
    $('#tes-consultar').disabled = true;
    $('#tes-corpo-contas').innerHTML = '<tr><td colspan="9" class="bb-vazio">Consultando as 9 contas na API do BB…</td></tr>';
    try {
      const dados = await getJson(`/api/tesouro/dia?data=${encodeURIComponent(dia)}`);
      estado.dados = dados;
      renderAviso(dados);
      renderResumo(dados.resumo);
      preencherContas(dados.contas);
      renderContas(dados);
      renderLancamentos();
    } catch (err) {
      notificar(`Falha ao consultar o Tesouro: ${err.message}`, 'erro');
      $('#tes-corpo-contas').innerHTML = '<tr><td colspan="9" class="bb-vazio">Não foi possível consultar.</td></tr>';
    } finally {
      barra?.classList.remove('ativo');
      $('#tes-consultar').disabled = false;
    }
  }

  async function carregarHistorico() {
    const inicio = $('#tes-hist-inicio').value;
    const fim = $('#tes-hist-fim').value;
    const q = new URLSearchParams();
    if (inicio) q.set('inicio', inicio);
    if (fim) q.set('fim', fim);
    const corpo = $('#tes-corpo-hist');
    try {
      const dados = await getJson(`/api/tesouro/historico?${q.toString()}`);
      if (!dados.linhas?.length) {
        corpo.innerHTML = '<tr><td colspan="8" class="bb-vazio">Nenhum dia consultado neste período.</td></tr>';
        $('#tes-rodape-hist').innerHTML = '';
        return;
      }
      corpo.innerHTML = dados.linhas
        .map(
          (l) => `<tr>
          <td class="bb-td-data">${dataBr(l.data)}</td>
          <td class="num bb-valor-c">${fmt(l.receita_liquida)}</td>
          <td class="num">${l.estornos ? fmt(l.estornos) : '—'}</td>
          <td class="num bb-valor-d">${fmt(l.despesas)}</td>
          <td class="num" title="${escapeHtml(horaBr(l.saldo_consultado_em))}">${fmt(l.saldo_final)}</td>
          <td class="num">${fmt(l.rendimento)}</td>
          <td>${badgeSituacao(l.situacao_rendimento)}</td>
          <td class="bb-col-acao"><button type="button" class="btn btn-fantasma btn-sm" data-abrir="${l.data}">Abrir</button></td>
        </tr>`
        )
        .join('');
      const t = dados.totais || {};
      $('#tes-rodape-hist').innerHTML = `<tr class="tes-total">
        <td>Total</td>
        <td class="num">${fmt(t.receita_liquida)}</td>
        <td class="num">${fmt(t.estornos)}</td>
        <td class="num">${fmt(t.despesas)}</td>
        <td></td>
        <td class="num" title="Soma só dos rendimentos conferidos/estimados">${fmt(t.rendimento)}</td>
        <td colspan="2"></td>
      </tr>`;
    } catch (err) {
      notificar(`Falha ao carregar o histórico: ${err.message}`, 'erro');
    }
  }

  function ativarAba(nome) {
    document.querySelectorAll('.abas .aba').forEach((b) => b.classList.toggle('ativa', b.dataset.aba === nome));
    document.querySelectorAll('.painel-aba').forEach((p) => p.classList.toggle('ativo', p.dataset.painel === nome));
    if (nome === 'historico') carregarHistorico();
  }

  function temaSync() {
    const escuro = document.documentElement.dataset.tema === 'escuro';
    const claro = document.querySelector('.icone-claro');
    const esc = document.querySelector('.icone-escuro');
    if (claro && esc) {
      claro.style.display = escuro ? 'none' : '';
      esc.style.display = escuro ? '' : 'none';
    }
  }

  function init() {
    temaSync();
    $('#btn-tema')?.addEventListener('click', () => {
      const atual = document.documentElement.dataset.tema === 'escuro' ? 'claro' : 'escuro';
      document.documentElement.dataset.tema = atual;
      localStorage.setItem('fundeb-tema', atual);
      temaSync();
    });
    document.querySelectorAll('.abas .aba').forEach((btn) => {
      btn.addEventListener('click', () => ativarAba(btn.dataset.aba));
    });

    const inicio = $('#tes-hist-inicio');
    if (inicio && !inicio.value) inicio.value = `${$('#tes-hist-fim').value.slice(0, 8)}01`;

    $('#tes-consultar').addEventListener('click', consultarDia);
    $('#tes-data').addEventListener('change', consultarDia);
    $('#tes-anterior').addEventListener('click', () => {
      $('#tes-data').value = moverDiaUtil($('#tes-data').value, -1);
      consultarDia();
    });
    $('#tes-proximo').addEventListener('click', () => {
      const max = $('#tes-data').max;
      const prox = moverDiaUtil($('#tes-data').value, 1);
      if (max && prox > max) return;
      $('#tes-data').value = prox;
      consultarDia();
    });
    $('#tes-conta').addEventListener('change', renderLancamentos);
    $('#tes-categoria').addEventListener('change', renderLancamentos);
    $('#tes-hist-aplicar').addEventListener('click', carregarHistorico);
    $('#tes-corpo-hist').addEventListener('click', (ev) => {
      const btn = ev.target.closest('[data-abrir]');
      if (!btn) return;
      $('#tes-data').value = btn.dataset.abrir;
      ativarAba('dia');
      consultarDia();
    });

    consultarDia();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
