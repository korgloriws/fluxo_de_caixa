/* Módulo Tesouro — fluxo diário das contas do Tesouro (API Extratos BB). */
(() => {
  const $ = (sel) => document.querySelector(sel);
  const estado = { dados: null, tempoCarregamento: null, modalReconsultaCarregando: false, tempoModalReconsulta: null };
  const CHAVE_DATA_FLUXO = 'tesouro.dataFluxo';
  const CHAVE_DATA_REND = 'tesouro.dataRendimento';

  function dataFiltroValida(dia, max) {
    if (!dia || !/^\d{4}-\d{2}-\d{2}$/.test(dia)) return false;
    return !(max && dia > max);
  }

  function persistirDataFiltro(dia, { inputId, chaveStorage, paramUrl }) {
    if (!dataFiltroValida(dia, $(inputId)?.max)) return;
    localStorage.setItem(chaveStorage, dia);
    try {
      const url = new URL(window.location.href);
      url.searchParams.set(paramUrl, dia);
      history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`);
    } catch {
      /* ignore */
    }
  }

  function restaurarDatasFiltro() {
    const params = new URLSearchParams(location.search);
    const diaFluxo = params.get('data') || localStorage.getItem(CHAVE_DATA_FLUXO);
    if (dataFiltroValida(diaFluxo, $('#tes-data')?.max)) $('#tes-data').value = diaFluxo;
    const diaRend = params.get('rend') || localStorage.getItem(CHAVE_DATA_REND);
    if (dataFiltroValida(diaRend, $('#tes-rend-data')?.max)) $('#tes-rend-data').value = diaRend;
  }

  function tesCarregando(ativo, mensagem = 'Consultando…') {
    const el = $('#tes-carregando');
    if (!el) return;
    if (!ativo) {
      if (estado.tempoCarregamento) {
        clearInterval(estado.tempoCarregamento);
        estado.tempoCarregamento = null;
      }
      el.hidden = true;
      $('#barra-carregando')?.classList.remove('ativo');
      return;
    }
    const inicio = performance.now();
    const texto = $('#tes-carregando-texto');
    const tempo = $('#tes-carregando-tempo');
    if (texto) texto.textContent = mensagem;
    if (tempo) tempo.textContent = '0,0 s';
    el.hidden = false;
    $('#barra-carregando')?.classList.add('ativo');
    if (estado.tempoCarregamento) clearInterval(estado.tempoCarregamento);
    estado.tempoCarregamento = setInterval(() => {
      const s = (performance.now() - inicio) / 1000;
      if (tempo) {
        tempo.textContent = `${s.toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 })} s`;
      }
    }, 100);
  }

  const moeda = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
  const fmt = (v) => (v === null || v === undefined ? '—' : moeda.format(Number(v)));

  const SITUACOES = {
    ok: ['Conferido', 'bb-badge--c'],
    estimado: ['Estimado', ''],
    parcial: ['Dia em andamento', ''],
    conferir: ['Conferir', 'bb-badge--d'],
    mesma_consulta: ['Mesma consulta', ''],
    sem_saldo_anterior: ['Sem saldo anterior', ''],
    sem_saldo: ['Sem saldo', ''],
    saldo_repetido: ['Saldo repetido', ''],
  };

  function origemSaldo(qualidade, dataSaldo, consultadoEm) {
    const quando = consultadoEm ? ` · consultado ${horaBr(consultadoEm)}` : '';
    if (qualidade === 'fechamento') return `retrato de fechamento${quando}`;
    if (qualidade === 'estimado') return `saldo estimado (reconstruído)${quando}`;
    if (qualidade === 'parcial') return `consulta no próprio dia${quando}`;
    if (qualidade === 'conta') return `saldo da conta${quando}`;
    if (qualidade === 'repetido') return `sem consulta no dia · repetido de ${dataBr(dataSaldo)}`;
    return 'ainda não gravado';
  }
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

  function renderFechamentoAviso(fechamento, id = 'tes-aviso-fechamento') {
    const el = $(`#${id}`);
    if (!el) return;
    if (!fechamento?.mensagem) {
      el.hidden = true;
      return;
    }
    el.hidden = false;
    el.innerHTML = `<strong>Dia em aberto</strong><span>${escapeHtml(fechamento.mensagem)}</span>`;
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
    $('#tes-saldo-anterior-info').textContent = vazio
      ? ''
      : origemSaldo(r.qualidade_saldo_anterior, r.saldo_anterior_data, r.saldo_anterior_consultado_em);
    $('#tes-receita').textContent = vazio ? '—' : fmt(r.receita_liquida);
    $('#tes-receita-info').textContent = vazio
      ? ''
      : `bruta ${fmt(r.receitas)} − deduções ${fmt(r.deducoes)}`;
    $('#tes-despesa').textContent = vazio ? '—' : fmt(r.despesas);
    $('#tes-despesa-info').textContent = vazio || !r.estornos ? '' : `estornos ${fmt(r.estornos)}`;
    $('#tes-saldo-final').textContent = vazio ? '—' : fmt(r.saldo_final);
    $('#tes-saldo-final-info').textContent = vazio
      ? ''
      : origemSaldo(r.qualidade_saldo, r.saldo_data, r.saldo_consultado_em);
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

  const numeroBr = (v) =>
    v === null || v === undefined ? '' : Number(v).toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  const STATUS_DIA = { aberto: 'Em aberto', fechado: 'Fechado', conferido: 'Conferido' };

  function caixaTravada() {
    return estado.dados?.status === 'conferido';
  }

  function celulaManual(c, campo, rotulo) {
    const v = c.valores?.[campo];
    if (caixaTravada()) return v ? fmt(v) : '—';
    return campoManual(c, campo, rotulo);
  }

  function campoManual(c, campo, rotulo) {
    const v = c.valores?.[campo];
    let dica = '';
    if ((campo === 'saldo_cc' || campo === 'aplicado') && (v === null || v === undefined) && c.saldo) {
      const anterior = campo === 'saldo_cc' ? c.saldo.saldo_cc : c.saldo.invest_resgate_auto;
      dica = numeroBr(anterior);
    }
    return `<input type="text" inputmode="decimal" class="entrada tes-input" data-manual="${escapeHtml(c.conta)}"
      data-campo="${campo}" value="${numeroBr(v)}" placeholder="${escapeHtml(dica || '0,00')}"
      aria-label="${escapeHtml(rotulo)} ${escapeHtml(c.exibicao)}">`;
  }

  function linhaManual(c) {
    const s = c.saldo || {};
    let info = 'Caixa · digitar os valores do dia';
    if (c.atualizado_em) info = `salvo ${horaBr(c.atualizado_em)}${c.atualizado_por ? ` por ${c.atualizado_por}` : ''}`;
    const repetido = s.repetido ? `<br><small>saldo repetido de ${dataBr(s.data)}</small>` : '';
    return `<tr class="tes-linha-manual" data-linha-manual="${escapeHtml(c.conta)}">
      <td><strong>${escapeHtml(c.exibicao)}</strong><br><small>${escapeHtml(c.nome)}</small><br><small class="tes-manual-info">${escapeHtml(info)}</small></td>
      <td class="num">${celulaManual(c, 'receita', 'Receitas')}</td>
      <td class="num">${celulaManual(c, 'deducao', 'Deduções')}</td>
      <td class="num">${celulaManual(c, 'despesa', 'Despesas')}</td>
      <td class="num">—</td>
      <td class="num">—</td>
      <td class="num">${celulaManual(c, 'saldo_cc', 'Saldo CC')}</td>
      <td class="num">${celulaManual(c, 'aplicado', 'Aplicado')}${repetido}</td>
    </tr>`;
  }

  async function salvarManual(conta) {
    const dados = estado.dados;
    if (!dados) return;
    const corpo = { data: dados.data, conta };
    document.querySelectorAll(`[data-manual="${conta}"]`).forEach((el) => {
      corpo[el.dataset.campo] = el.value.trim();
    });
    try {
      const url = window.withRoot ? window.withRoot('/api/tesouro/manual') : '/api/tesouro/manual';
      const resp = await fetch(url, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(corpo),
      });
      const json = await resp.json().catch(() => ({}));
      if (resp.status === 401) {
        window.AuthUI?.abrirLogin?.();
        throw new Error('Faça login para salvar os valores da Caixa.');
      }
      if (!resp.ok) throw new Error(json.detail || `HTTP ${resp.status}`);
      const c = dados.contas.find((x) => x.conta === conta);
      Object.assign(c, {
        valores: json.conta.valores,
        saldo: json.conta.saldo,
        atualizado_em: json.conta.atualizado_em,
        atualizado_por: json.conta.atualizado_por,
        totais: { ...c.totais, receita: json.conta.totais.receita, deducao: json.conta.totais.deducao, despesa: json.conta.totais.despesa },
      });
      dados.resumo = json.resumo;
      dados.rendimento_contas = json.rendimento_contas;
      renderResumo(dados.resumo);
      renderContas(dados);
      notificar(`${c.exibicao}: valores salvos.`, 'sucesso');
    } catch (err) {
      notificar(`Não foi possível salvar: ${err.message}`, 'erro');
    }
  }

  function renderContas(dados) {
    const corpo = $('#tes-corpo-contas');
    const lanc = dados.lancamentos || [];
    if (!dados.contas?.length) {
      corpo.innerHTML = '<tr><td colspan="8" class="bb-vazio">Sem dados.</td></tr>';
      $('#tes-rodape-contas').innerHTML = '';
      return;
    }
    const soma = { receita: 0, deducao: 0, despesa: 0, interna: 0, aplicacao: 0, cc: 0, ra: 0 };
    corpo.innerHTML = dados.contas
      .map((c) => {
        if (c.erro) {
          return `<tr><td><strong>${escapeHtml(c.exibicao)}</strong><br><small>${escapeHtml(c.nome)}</small></td>
            <td colspan="7" class="bb-valor-d">${escapeHtml(c.erro)}</td></tr>`;
        }
        const t = c.totais || {};
        const s = c.saldo || {};
        if (c.manual) {
          soma.receita += t.receita || 0;
          soma.deducao += t.deducao || 0;
          soma.despesa += t.despesa || 0;
          soma.cc += s.saldo_cc || 0;
          soma.ra += s.invest_resgate_auto || 0;
          return linhaManual(c);
        }
        const interna = liquidoPorConta(lanc, c.conta, 'interna');
        const aplic = liquidoPorConta(lanc, c.conta, 'aplicacao');
        soma.receita += t.receita || 0;
        soma.deducao += t.deducao || 0;
        soma.despesa += t.despesa || 0;
        soma.interna += interna;
        soma.aplicacao += aplic;
        soma.cc += s.saldo_cc || 0;
        soma.ra += s.invest_resgate_auto || 0;
        return `<tr>
          <td><strong>${escapeHtml(c.exibicao)}</strong><br><small>${escapeHtml(c.nome)}</small></td>
          <td class="num bb-valor-c">${t.receita ? fmt(t.receita) : '—'}</td>
          <td class="num bb-valor-d">${t.deducao ? fmt(t.deducao) : '—'}</td>
          <td class="num bb-valor-d">${t.despesa ? fmt(t.despesa) : '—'}</td>
          <td class="num">${interna ? fmt(interna) : '—'}</td>
          <td class="num">${aplic ? fmt(aplic) : '—'}</td>
          <td class="num">${fmt(s.saldo_cc)}</td>
          <td class="num">${fmt(s.invest_resgate_auto)}</td>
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
    </tr>`;
  }

  const pct = (v) => (v === null || v === undefined ? '—' : `${Number(v).toLocaleString('pt-BR', { minimumFractionDigits: 4, maximumFractionDigits: 4 })}%`);

  function motivoSemRendimento(r) {
    const motivos = {
      sem_saldo_anterior: 'O dia útil anterior não tem saldo da conta gravado (nenhuma consulta foi feita naquele dia).',
      sem_saldo: 'Este dia ainda não tem saldo da conta gravado.',
      saldo_repetido: 'Um dos dias não teve consulta e herdou o saldo de outro dia; a diferença não seria rendimento.',
      mesma_consulta:
        'Saldo anterior e final vieram da mesma consulta (mesmo aplicado atual); o rendimento não é calculado aqui.',
    };
    return motivos[r?.situacao_rendimento] || '';
  }

  function renderRendimento() {
    const dados = estado.rend;
    if (!dados) return;
    renderFechamentoAviso(dados.fechamento, 'tes-rend-aviso-fechamento');
    const r = dados.resumo;
    const rc = dados.rendimento_contas;
    const conta = $('#tes-rend-conta').value;
    const selecionada = conta ? rc?.contas?.find((c) => c.conta === conta) : null;
    const fonte = selecionada || rc?.total;

    const nomeAlvo = selecionada ? `${selecionada.exibicao} · ${selecionada.nome}` : 'Total Tesouro';
    $('#tes-rend-titulo').textContent = `Passo a passo de ${dataBr(dados.data)} — ${nomeAlvo}`;

    const partes = [];
    if (dados.aviso) partes.push(`<span>${escapeHtml(dados.aviso)}</span>`);
    (dados.erros || []).forEach((e) => partes.push(`<small>${escapeHtml(e.conta)}: ${escapeHtml(e.erro)}</small>`));
    const motivo = motivoSemRendimento(r);
    if (motivo) partes.push(`<span>${escapeHtml(motivo)}</span>`);
    if (rc?.dia_em_andamento && fonte?.rendimento !== null && fonte?.rendimento !== undefined) {
      partes.push('<span>Dia em andamento: o rendimento muda até a última consulta do dia.</span>');
    }
    const aviso = $('#tes-rend-aviso');
    aviso.hidden = !partes.length;
    aviso.className = `bb-aviso ${dados.erros?.length ? 'bb-aviso--erro' : 'bb-aviso--prod'}`;
    aviso.innerHTML = partes.length ? `<strong>Atenção</strong>${partes.join('')}` : '';

    if (!r || !fonte) {
      $('#tes-rend-passos').innerHTML = '';
    } else {
      const passos = [
        ['Saldo anterior (banco)', fonte.saldo_anterior, origemSaldo(r.qualidade_saldo_anterior, r.saldo_anterior_data, r.saldo_anterior_consultado_em), ''],
        ['+ Receitas', fonte.receita, 'créditos externos', 'bb-valor-c'],
        ['− Deduções', -fonte.deducao, 'FUNDEB / PASEP', 'bb-valor-d'],
        ['+ Estornos', fonte.estorno, 'devoluções creditadas', 'bb-valor-c'],
        ['− Despesas', -fonte.saidas, 'pagamentos e transferências para fora do Tesouro', 'bb-valor-d'],
      ];
      if (selecionada) {
        passos.push(['± Transferências internas', fonte.interna_liquida, 'entre as contas do Tesouro (líquido)', '']);
      }
      passos.push(
        ['= Saldo só com os lançamentos', fonte.saldo_sem_rendimento, 'o que o saldo seria sem rendimento', 'tes-passo-sub'],
        ['Saldo final (banco)', fonte.saldo_final, origemSaldo(r.qualidade_saldo, r.saldo_data, r.saldo_consultado_em), 'tes-passo-sub'],
        ['= Rendimento', fonte.rendimento, `saldo final − saldo só com os lançamentos · ${pct(fonte.taxa_dia)} no dia`, 'tes-passo-total']
      );
      $('#tes-rend-passos').innerHTML = passos
        .map(
          ([rotulo, valor, nota, classe]) => `<div class="tes-passo ${classe}">
            <span class="tes-passo-rotulo">${escapeHtml(rotulo)}<small>${escapeHtml(nota)}</small></span>
            <strong class="num">${fmt(valor)}</strong>
          </div>`
        )
        .join('');
    }

    const corpo = $('#tes-corpo-rend');
    if (!rc?.contas?.length) {
      corpo.innerHTML = '<tr><td colspan="9" class="bb-vazio">Sem dados.</td></tr>';
      $('#tes-rodape-rend').innerHTML = '';
      return;
    }
    const linha = (c) => `
      <td class="num">${fmt(c.saldo_anterior)}</td>
      <td class="num bb-valor-c">${c.entradas ? fmt(c.entradas) : '—'}</td>
      <td class="num bb-valor-d">${c.saidas ? fmt(-c.saidas) : '—'}</td>
      <td class="num">${c.interna_liquida ? fmt(c.interna_liquida) : '—'}</td>
      <td class="num">${fmt(c.saldo_sem_rendimento)}</td>
      <td class="num">${fmt(c.saldo_final)}</td>
      <td class="num ${c.rendimento < 0 ? 'bb-valor-d' : ''}"><strong>${fmt(c.rendimento)}</strong></td>
      <td class="num">${pct(c.taxa_dia)}</td>`;
    corpo.innerHTML = rc.contas
      .filter((c) => !conta || c.conta === conta)
      .map((c) => `<tr><td><strong>${escapeHtml(c.exibicao)}</strong><br><small>${escapeHtml(c.nome)}</small></td>${linha(c)}</tr>`)
      .join('');
    $('#tes-rodape-rend').innerHTML = conta ? '' : `<tr class="tes-total"><td>Total Tesouro</td>${linha(rc.total)}</tr>`;
  }

  function preencherContasRendimento(contas) {
    const sel = $('#tes-rend-conta');
    if (sel.dataset.pronto || !contas?.length) return;
    contas.forEach((c) => {
      const opt = document.createElement('option');
      opt.value = c.conta;
      opt.textContent = `${c.exibicao} · ${c.nome}`;
      sel.appendChild(opt);
    });
    sel.dataset.pronto = '1';
  }

  async function consultarRendimento() {
    const dia = $('#tes-rend-data').value;
    if (!dia) return;
    persistirDataFiltro(dia, { inputId: '#tes-rend-data', chaveStorage: CHAVE_DATA_REND, paramUrl: 'rend' });
    $('#tes-rend-consultar').disabled = true;
    tesCarregando(true, 'Carregando rendimento…');
    $('#tes-corpo-rend').innerHTML = '<tr><td colspan="9" class="bb-vazio">Consultando…</td></tr>';
    try {
      estado.rend = await getJson(`/api/tesouro/rendimento?data=${encodeURIComponent(dia)}`);
      preencherContasRendimento(estado.rend.rendimento_contas?.contas);
      renderRendimento();
    } catch (err) {
      notificar(`Falha ao consultar o rendimento: ${err.message}`, 'erro');
      $('#tes-corpo-rend').innerHTML = '<tr><td colspan="9" class="bb-vazio">Não foi possível consultar.</td></tr>';
    } finally {
      tesCarregando(false);
      $('#tes-rend-consultar').disabled = false;
    }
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
      corpo.innerHTML = '<tr><td colspan="7" class="bb-vazio">Nenhum lançamento com estes filtros.</td></tr>';
      return;
    }
    corpo.innerHTML = lista
      .map(
        (l) => `<tr>
        <td class="bb-td-data">${escapeHtml(l.data_exibicao)}</td>
        <td class="bb-td-hora">${escapeHtml(l.hora_exibicao || l.hora || '—')}</td>
        <td>${escapeHtml(l.conta_exibicao)}</td>
        <td><span class="bb-badge ${CLASSE_CATEGORIA[l.categoria] || ''}">${escapeHtml(l.categoria_rotulo)}</span></td>
        <td class="num ${l.sinal === 'D' ? 'bb-valor-d' : 'bb-valor-c'}">${l.sinal === 'D' ? '−' : ''}${escapeHtml(l.valor_exibicao)}</td>
        <td class="bb-td-hist">${escapeHtml(l.historico)}</td>
        <td class="bb-col-comp bb-comp" title="${escapeHtml(l.complemento)}">${escapeHtml(l.complemento || l.contrapartida || '—')}</td>
      </tr>`
      )
      .join('');
  }

  function precisaSenhaReconsulta() {
    const dia = $('#tes-data')?.value;
    const max = $('#tes-data')?.max;
    if (!dia) return false;
    if (max && dia < max) return true;
    return !!(estado.dados?.data === dia && estado.dados?.imutavel);
  }

  function atualizarBotoes(dados) {
    const btnConf = $('#tes-conferir');
    if (!btnConf) return;
    btnConf.hidden = true;
    const btn = $('#tes-consultar');
    btn.disabled = false;
    btn.title = precisaSenhaReconsulta()
      ? 'Dia fechado ou anterior — consulta à API exige sua senha e pode alterar os valores gravados'
      : '';
  }

  function setModalReconsultaCarregando(ativo) {
    estado.modalReconsultaCarregando = ativo;
    const conteudo = $('#tes-modal-reconsulta-conteudo');
    const load = $('#tes-modal-reconsulta-carregando');
    const painel = $('#tes-modal-reconsulta-painel');
    if (painel) painel.setAttribute('aria-busy', ativo ? 'true' : 'false');
    if (!ativo) {
      if (estado.tempoModalReconsulta) {
        clearInterval(estado.tempoModalReconsulta);
        estado.tempoModalReconsulta = null;
      }
      if (load) load.hidden = true;
      if (conteudo) conteudo.hidden = false;
      return;
    }
    if (conteudo) conteudo.hidden = true;
    if (load) load.hidden = false;
    const inicio = performance.now();
    const tempo = $('#tes-modal-reconsulta-loading-tempo');
    if (tempo) tempo.textContent = '0,0 s';
    if (estado.tempoModalReconsulta) clearInterval(estado.tempoModalReconsulta);
    estado.tempoModalReconsulta = setInterval(() => {
      const s = (performance.now() - inicio) / 1000;
      if (tempo) {
        tempo.textContent = `${s.toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 })} s`;
      }
    }, 100);
  }

  function fecharModalReconsulta() {
    if (estado.modalReconsultaCarregando) return;
    const modal = $('#tes-modal-reconsulta');
    if (modal) modal.classList.remove('aberto');
    setModalReconsultaCarregando(false);
    $('#tes-modal-senha').value = '';
  }

  function abrirModalReconsulta() {
    const dia = $('#tes-data').value;
    $('#tes-modal-reconsulta-dia').textContent = dataBr(dia);
    $('#tes-modal-senha').value = '';
    setModalReconsultaCarregando(false);
    const modal = $('#tes-modal-reconsulta');
    modal.classList.add('aberto');
    setTimeout(() => $('#tes-modal-senha')?.focus(), 60);
  }

  async function aplicarRespostaDia(dados) {
    estado.dados = dados;
    renderAviso(dados);
    renderFechamentoAviso(dados.fechamento);
    renderResumo(dados.resumo);
    preencherContas(dados.contas);
    renderContas(dados);
    renderLancamentos();
    atualizarBotoes(dados);
  }

  async function conferirDia() {
    const dia = $('#tes-data').value;
    if (!dia || !confirm(`Conferir e travar o dia ${dataBr(dia)}? Os valores serão congelados no banco local.`)) return;
    try {
      const url = window.withRoot ? window.withRoot('/api/tesouro/conferir') : '/api/tesouro/conferir';
      const resp = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ data: dia }),
      });
      const dados = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(dados.detail || `HTTP ${resp.status}`);
      estado.dados = dados;
      renderAviso(dados);
      renderFechamentoAviso(dados.fechamento);
      renderResumo(dados.resumo);
      renderContas(dados);
      renderLancamentos();
      renderRendimento();
      atualizarBotoes(dados);
      notificar('Dia conferido e travado.', 'sucesso');
    } catch (err) {
      notificar(`Falha ao conferir: ${err.message}`, 'erro');
    }
  }

  async function executarConsultaApi(dia, { senha = null } = {}) {
    persistirDataFiltro(dia, { inputId: '#tes-data', chaveStorage: CHAVE_DATA_FLUXO, paramUrl: 'data' });
    $('#tes-consultar').disabled = true;
    tesCarregando(true, 'Consultando as 9 contas na API do BB…');
    $('#tes-corpo-contas').innerHTML = '<tr><td colspan="8" class="bb-vazio">Consultando as 9 contas na API do BB…</td></tr>';
    try {
      let dados;
      if (senha) {
        const url = window.withRoot ? window.withRoot('/api/tesouro/dia/reconsultar') : '/api/tesouro/dia/reconsultar';
        const resp = await fetch(url, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ data: dia, senha }),
        });
        dados = await resp.json().catch(() => ({}));
        if (resp.status === 401) {
          window.AuthUI?.abrirLogin?.();
          throw new Error('Faça login para reconsultar dias fechados.');
        }
        if (!resp.ok) throw new Error(dados.detail || `HTTP ${resp.status}`);
      } else {
        dados = await getJson(`/api/tesouro/dia?data=${encodeURIComponent(dia)}`);
      }
      await aplicarRespostaDia(dados);
      if (dados.reconsulta_api) {
        notificar('Dia atualizado com nova consulta à API.', 'sucesso');
      }
    } catch (err) {
      notificar(`Falha ao consultar o Tesouro: ${err.message}`, 'erro');
      $('#tes-corpo-contas').innerHTML = '<tr><td colspan="8" class="bb-vazio">Não foi possível consultar.</td></tr>';
      throw err;
    } finally {
      tesCarregando(false);
      $('#tes-consultar').disabled = false;
    }
  }

  async function carregarDiaExibicao() {
    const dia = $('#tes-data').value;
    if (!dia) return;
    persistirDataFiltro(dia, { inputId: '#tes-data', chaveStorage: CHAVE_DATA_FLUXO, paramUrl: 'data' });
    tesCarregando(true, 'Carregando…');
    try {
      const dados = await getJson(`/api/tesouro/dia?data=${encodeURIComponent(dia)}`);
      await aplicarRespostaDia(dados);
    } catch (err) {
      notificar(`Falha ao carregar o dia: ${err.message}`, 'erro');
    } finally {
      tesCarregando(false);
    }
  }

  function consultarDia() {
    const dia = $('#tes-data').value;
    if (!dia) return;
    if (precisaSenhaReconsulta()) {
      abrirModalReconsulta();
      return;
    }
    executarConsultaApi(dia);
  }

  async function carregarHistorico() {
    const inicio = $('#tes-hist-inicio').value;
    const fim = $('#tes-hist-fim').value;
    const q = new URLSearchParams();
    if (inicio) q.set('inicio', inicio);
    if (fim) q.set('fim', fim);
    const corpo = $('#tes-corpo-hist');
    tesCarregando(true, 'Carregando histórico…');
    try {
      const dados = await getJson(`/api/tesouro/historico?${q.toString()}`);
      if (!dados.linhas?.length) {
        corpo.innerHTML = '<tr><td colspan="9" class="bb-vazio">Nenhum dia consultado neste período.</td></tr>';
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
          <td><span class="bb-badge">${escapeHtml(STATUS_DIA[l.status_dia] || l.status_dia || '—')}</span></td>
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
        <td class="num" title="Soma só dos rendimentos conferidos">${fmt(t.rendimento)}</td>
        <td colspan="3"></td>
      </tr>`;
    } catch (err) {
      notificar(`Falha ao carregar o histórico: ${err.message}`, 'erro');
    } finally {
      tesCarregando(false);
    }
  }

  function ativarAba(nome) {
    document.querySelectorAll('.abas .aba').forEach((b) => b.classList.toggle('ativa', b.dataset.aba === nome));
    document.querySelectorAll('.painel-aba').forEach((p) => p.classList.toggle('ativo', p.dataset.painel === nome));
    if (nome === 'historico') carregarHistorico();
    if (nome === 'rendimento' && !estado.rend) consultarRendimento();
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
    $('#tes-modal-reconsulta-cancelar')?.addEventListener('click', fecharModalReconsulta);
    $('#tes-modal-reconsulta')?.addEventListener('click', (ev) => {
      if (ev.target.id === 'tes-modal-reconsulta' && !estado.modalReconsultaCarregando) fecharModalReconsulta();
    });
    $('#tes-modal-senha')?.addEventListener('keydown', (ev) => {
      if (estado.modalReconsultaCarregando) return;
      if (ev.key === 'Escape') fecharModalReconsulta();
      if (ev.key === 'Enter') $('#tes-modal-reconsulta-confirmar')?.click();
    });
    $('#tes-modal-reconsulta-confirmar')?.addEventListener('click', async () => {
      if (estado.modalReconsultaCarregando) return;
      const dia = $('#tes-data').value;
      const senha = $('#tes-modal-senha').value;
      if (!dia) return;
      if (!senha) {
        notificar('Informe sua senha.', 'aviso');
        return;
      }
      setModalReconsultaCarregando(true);
      try {
        await executarConsultaApi(dia, { senha });
        estado.modalReconsultaCarregando = false;
        setModalReconsultaCarregando(false);
        const modal = $('#tes-modal-reconsulta');
        if (modal) modal.classList.remove('aberto');
        $('#tes-modal-senha').value = '';
      } catch {
        setModalReconsultaCarregando(false);
        $('#tes-modal-senha')?.select();
      }
    });
    $('#tes-data').addEventListener('change', carregarDiaExibicao);
    $('#tes-anterior').addEventListener('click', () => {
      $('#tes-data').value = moverDiaUtil($('#tes-data').value, -1);
      carregarDiaExibicao();
    });
    $('#tes-proximo').addEventListener('click', () => {
      const max = $('#tes-data').max;
      const prox = moverDiaUtil($('#tes-data').value, 1);
      if (max && prox > max) return;
      $('#tes-data').value = prox;
      carregarDiaExibicao();
    });
    function aoSairCampoManual(ev) {
      const campo = ev.target.closest('[data-manual]');
      if (campo) salvarManual(campo.dataset.manual);
    }
    $('#tes-corpo-contas').addEventListener('change', aoSairCampoManual);
    $('#tes-corpo-contas').addEventListener('focusout', (ev) => {
      const campo = ev.target.closest('[data-manual]');
      if (!campo) return;
      const linha = ev.target.closest('[data-linha-manual]');
      if (linha && ev.relatedTarget && linha.contains(ev.relatedTarget)) return;
      salvarManual(campo.dataset.manual);
    });
    $('#tes-conta').addEventListener('change', renderLancamentos);
    $('#tes-categoria').addEventListener('change', renderLancamentos);
    $('#tes-hist-aplicar').addEventListener('click', carregarHistorico);

    $('#tes-rend-consultar').addEventListener('click', consultarRendimento);
    $('#tes-rend-data').addEventListener('change', consultarRendimento);
    $('#tes-rend-conta').addEventListener('change', renderRendimento);
    $('#tes-rend-anterior').addEventListener('click', () => {
      $('#tes-rend-data').value = moverDiaUtil($('#tes-rend-data').value, -1);
      consultarRendimento();
    });
    $('#tes-rend-proximo').addEventListener('click', () => {
      const max = $('#tes-rend-data').max;
      const prox = moverDiaUtil($('#tes-rend-data').value, 1);
      if (max && prox > max) return;
      $('#tes-rend-data').value = prox;
      consultarRendimento();
    });
    $('#tes-corpo-hist').addEventListener('click', (ev) => {
      const btn = ev.target.closest('[data-abrir]');
      if (!btn) return;
      $('#tes-data').value = btn.dataset.abrir;
      ativarAba('dia');
      carregarDiaExibicao();
    });

    restaurarDatasFiltro();
    carregarDiaExibicao();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
