import json
import logging
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from app_pdv.models import ItemVenda, Produto, Venda
from app_pdv.views import check_loja, loja_usa_taxa_servico

from .access import (
    TELAS_FISCAIS,
    requer_acesso_fiscal,
    telas_fiscais_do_usuario,
    usuario_pode_config_fiscal,
)
from .acbr_client import AcbrApiError
from .acbr_lib_client import AcbrLibError, acbr_lib_habilitada
from .focus_client import FocusNFeError
from .forms import (
    CancelarDocumentoForm,
    CartaCorrecaoForm,
    ContabilidadePeriodoForm,
    ContingenciaForm,
    EmitirAvulsaForm,
    dados_edicao_avulsa,
    dados_edicao_nfe,
    parse_itens_avulsa,
    parse_pagamentos_avulsa,
    total_itens_avulsa,
    EmitirDocumentoForm,
    EmitirLoteForm,
    EmitirNFeForm,
    LoteAvulsoForm,
    FocusIntegracaoForm,
    FiscalConfigForm,
    InutilizacaoForm,
    ManifestacaoForm,
    ProdutoDadosFiscaisForm,
    RegraTributariaForm,
)
from .models import (
    DocumentoFiscal,
    FiscalWebhookLog,
    InutilizacaoNumeracao,
    LoteEmissaoFiscal,
    NFeRecebida,
    ProdutoDadosFiscais,
    RegraTributaria,
)
from .services import (
    cancelar_documento,
    carta_correcao_documento,
    LOTE_EMISSAO_MAX_VENDAS,
    buscar_vendas_elegiveis_lote,
    emitir_documento,
    reemitir_documento,
    get_or_create_config,
    processar_lote_avulso_emissao,
    processar_lote_emissao,
    processar_webhook,
    testar_conexao_acbr,
    testar_conexao_focus,
    testar_status_acbr_lib,
    url_webhook_sistema,
)

logger = logging.getLogger(__name__)


def _ctx(request, loja, **extra):
    cfg = get_or_create_config(loja)
    base = {
        'loja': loja,
        'fiscal_config': cfg,
        'fiscal_telas': telas_fiscais_do_usuario(request.user, loja),
        'fiscal_pode_config': usuario_pode_config_fiscal(request.user, loja),
        'fiscal_telas_catalogo': TELAS_FISCAIS,
    }
    base.update(extra)
    return base


@login_required
@requer_acesso_fiscal
def fiscal_hub(request):
    loja = check_loja(request)
    cfg = get_or_create_config(loja)
    docs = DocumentoFiscal.objects.filter(loja=loja)
    pilares = [
        {'titulo': 'Integração API fiscal', 'desc': 'Token, ambiente, teste de conexão e gatilhos', 'url': 'fiscal_focus', 'icone': 'fa-plug', 'tela': 'config'},
        {'titulo': '1. Configurações', 'desc': 'Empresa, CRT, endereço e certificado digital', 'url': 'fiscal_config', 'icone': 'fa-building', 'tela': 'config'},
        {'titulo': '2. Matriz tributária', 'desc': 'NCM, CFOP, CSOSN/CST e alíquotas', 'url': 'fiscal_matriz', 'icone': 'fa-table', 'tela': 'matriz'},
        {'titulo': '3. Documentos', 'desc': 'NF-e / NFC-e / NFS-e emitidos', 'url': 'fiscal_documentos', 'icone': 'fa-file-invoice', 'tela': 'documentos'},
        {'titulo': '4. Webhooks', 'desc': 'Callbacks assíncronos da SEFAZ/API', 'url': 'fiscal_webhooks', 'icone': 'fa-bolt', 'tela': 'webhooks'},
        {'titulo': '5. NFC-e', 'desc': 'Cupom fiscal eletrônico do consumidor', 'url': 'fiscal_emitir', 'icone': 'fa-receipt', 'tela': 'nfce'},
        {'titulo': 'Emissão em lote', 'desc': 'Vendas PDV ou lote avulso por produto', 'url': 'fiscal_emitir_lote', 'icone': 'fa-layer-group', 'tela': 'lote'},
        {'titulo': 'Emissão avulsa', 'desc': 'NFC-e por produto (sem venda PDV)', 'url': 'fiscal_emitir_avulsa', 'icone': 'fa-box-open', 'tela': 'avulsa'},
        {'titulo': 'NF-e completa', 'desc': 'Modelo 55 com destinatário', 'url': 'fiscal_emitir_nfe', 'icone': 'fa-file-invoice', 'tela': 'nfe'},
        {'titulo': 'Cadastro NF-e', 'desc': 'Destinatários, transportador e volumes para importar', 'url': 'fiscal_cadastro', 'icone': 'fa-address-card', 'tela': 'nfe'},
        {'titulo': 'Contabilidade', 'desc': 'ZIP XML/PDF, e-mail e WhatsApp', 'url': 'fiscal_contabilidade', 'icone': 'fa-balance-scale', 'tela': 'contabilidade'},
        {'titulo': 'Relatórios fiscais', 'desc': 'Compras, documentos, vendas, SPED/Sintegra', 'url': 'fiscal_relatorios', 'icone': 'fa-chart-bar', 'tela': 'relatorios'},
        {'titulo': '6. Cancelamento / CC-e / Inutilização', 'desc': 'Ciclo de vida legal das notas', 'url': 'fiscal_inutilizacao', 'icone': 'fa-ban', 'tela': 'inutilizacao'},
        {'titulo': '7. Contingência', 'desc': 'Operação offline / SVC', 'url': 'fiscal_contingencia', 'icone': 'fa-wifi', 'tela': 'contingencia'},
        {'titulo': '8. Arquivos', 'desc': 'XML, DANFE/DANFCE e envio', 'url': 'fiscal_arquivos', 'icone': 'fa-folder-open', 'tela': 'arquivos'},
        {'titulo': '9. Reforma tributária', 'desc': 'Campos IBS/CBS / cClassTrib', 'url': 'fiscal_reforma', 'icone': 'fa-balance-scale', 'tela': 'reforma'},
        {'titulo': '10. Manifestação / Entradas', 'desc': 'NF-e recebidas e ciência', 'url': 'fiscal_manifestacao', 'icone': 'fa-inbox', 'tela': 'manifestacao'},
    ]
    telas_ok = telas_fiscais_do_usuario(request.user, loja)
    pode_config = usuario_pode_config_fiscal(request.user, loja)
    pilares = [
        p for p in pilares
        if (p['tela'] == 'config' and pode_config) or (p['tela'] != 'config' and p['tela'] in telas_ok)
    ]
    return render(request, 'app_pdv/fiscal/hub.html', _ctx(
        request, loja,
        pilares=pilares,
        stats={
            'autorizados': docs.filter(status='autorizado').count(),
            'processando': docs.filter(status='processando').count(),
            'erros': docs.filter(status='erro').count(),
            'regras': RegraTributaria.objects.filter(loja=loja, ativa=True).count(),
            'webhooks': FiscalWebhookLog.objects.filter(loja=loja).count(),
            'contingencia': cfg.contingencia_ativa,
        },
    ))


def _log_focus_acao(acao: str, loja_id: int, **kwargs):
    extras = ' '.join(f'{k}={v}' for k, v in kwargs.items())
    logging.getLogger('app_pdv.fiscal').info(
        'fiscal_focus acao=%s loja=%s %s', acao, loja_id, extras.strip(),
    )


def _salvar_pfx_lib(loja, uploaded) -> str:
    """Grava PFX em MEDIA_ROOT/fiscal/certs/<loja_id>/certificado.pfx e devolve path relativo."""
    from pathlib import Path

    from django.conf import settings as dj_settings

    media = Path(dj_settings.MEDIA_ROOT)
    pasta = media / 'fiscal' / 'certs' / str(loja.id)
    pasta.mkdir(parents=True, exist_ok=True)
    destino = pasta / 'certificado.pfx'
    with destino.open('wb') as fh:
        for chunk in uploaded.chunks():
            fh.write(chunk)
    return str(destino.relative_to(media)).replace('\\', '/')


def _focus_integracao_page(request, loja, *, form=None):
    cfg = get_or_create_config(loja)
    if (cfg.provedor_emissao or '') != 'lib':
        cfg.provedor_emissao = 'lib'
        cfg.save(update_fields=['provedor_emissao'])
    if not (cfg.ambiente or '').strip():
        cfg.ambiente = 'homologacao'
        cfg.save(update_fields=['ambiente'])
    webhook_sugerida = url_webhook_sistema(request)
    if form is None:
        form = FocusIntegracaoForm(instance=cfg)
    gatilhos = []
    lib_on = acbr_lib_habilitada()
    lib_pfx_path = (cfg.acbr_lib_pfx_path or '').strip()
    lib_pfx_ok = bool(lib_pfx_path)
    lib_pfx_nome = Path(lib_pfx_path).name if lib_pfx_ok else ''
    lib_pfx_senha_ok = bool((cfg.acbr_lib_pfx_senha or '').strip())
    checklist = [
        {'ok': True, 'texto': 'Provedor: ACBrLib Pro (SEFAZ direto)'},
        {'ok': lib_on, 'texto': 'ACBrLib: ACBR_LIB_ENABLED no servidor'},
        {'ok': lib_pfx_ok, 'texto': 'ACBrLib: certificado A1 (.pfx) enviado'},
        {'ok': bool(''.join(c for c in (cfg.cnpj or loja.cnpj or '') if c.isdigit())), 'texto': 'CNPJ do emitente preenchido'},
        {'ok': cfg.ambiente == 'homologacao' or cfg.ambiente == 'producao', 'texto': f'Ambiente: {cfg.get_ambiente_display()}'},
        {'ok': bool(cfg.emite_nfce or cfg.emite_nfe), 'texto': 'Tipo de documento habilitado (NF-e / NFC-e)'},
        {'ok': bool(cfg.csc_id and cfg.csc_token) if cfg.emite_nfce else True, 'texto': 'CSC NFC-e (obrigatório na SEFAZ para cupom)'},
    ]
    return render(
        request,
        'app_pdv/fiscal/focus_integracao.html',
        _ctx(
            request,
            loja,
            form=form,
            webhook_sugerida=webhook_sugerida,
            gatilhos=gatilhos,
            checklist=checklist,
            acbr_lib_habilitada=lib_on,
            acbr_lib_pfx_ok=lib_pfx_ok,
            acbr_lib_pfx_nome=lib_pfx_nome,
            acbr_lib_pfx_senha_ok=lib_pfx_senha_ok,
            provedor_atual='lib',
        ),
    )


def _mensagem_documento_enviado(request, doc, prefixo: str):
    """Tarja vermelha em erro/denegado; verde só quando autorizou."""
    texto = f'{prefixo} — ref {doc.ref} ({doc.status}).'
    if doc.status in ('erro', 'denegado', 'rejeitado', 'cancelado'):
        messages.error(request, texto)
    elif doc.status in ('autorizado',):
        messages.success(request, texto)
    else:
        messages.info(request, texto)


@login_required
@requer_acesso_fiscal
@require_http_methods(['GET', 'POST'])
def fiscal_focus(request):
    loja = check_loja(request)
    if request.method == 'POST':
        acao = request.POST.get('acao', 'desconhecida')
        _log_focus_acao('legacy_post', loja.id, acao_post=acao, path=request.path)
        messages.warning(
            request,
            'Use os botões Salvar ou Testar conexão na tela (URLs dedicadas). Ação antiga ignorada.',
        )
        return redirect('fiscal_focus')
    return _focus_integracao_page(request, loja)


@login_required
@requer_acesso_fiscal
@require_POST
def fiscal_focus_salvar(request):
    loja = check_loja(request)
    cfg = get_or_create_config(loja)
    _log_focus_acao('salvar', loja.id)
    form = FocusIntegracaoForm(request.POST, request.FILES, instance=cfg)
    if form.is_valid():
        obj = form.save(commit=False)
        obj.provedor_emissao = 'lib'
        uploaded = form.cleaned_data.get('acbr_lib_pfx_arquivo')
        if uploaded:
            obj.acbr_lib_pfx_path = _salvar_pfx_lib(loja, uploaded)
        obj.save()
        _log_focus_acao(
            'salvar_ok', loja.id,
            ambiente=obj.ambiente, provedor='lib', pfx=bool(obj.acbr_lib_pfx_path),
        )
        messages.success(request, 'Integração fiscal salva.')
    else:
        _log_focus_acao('salvar_invalid', loja.id, erros=form.errors.as_json())
        messages.error(request, 'Corrija os campos antes de salvar.')
        return _focus_integracao_page(request, loja, form=form)
    return redirect('fiscal_focus')


@login_required
@requer_acesso_fiscal
@require_POST
def fiscal_focus_testar(request):
    loja = check_loja(request)
    cfg = get_or_create_config(loja)
    _log_focus_acao('testar', loja.id)
    form = FocusIntegracaoForm(request.POST, request.FILES, instance=cfg)
    if not form.is_valid():
        _log_focus_acao('testar_form_invalid', loja.id, erros=form.errors.as_json())
        messages.error(request, 'Corrija os campos do formulário antes de testar a conexão.')
        return _focus_integracao_page(request, loja, form=form)
    cfg = form.save(commit=False)
    uploaded = form.cleaned_data.get('acbr_lib_pfx_arquivo')
    if uploaded:
        cfg.acbr_lib_pfx_path = _salvar_pfx_lib(loja, uploaded)
    cfg.save()
    try:
        teste = testar_conexao_acbr(cfg)
        _log_focus_acao(
            'testar_ok', loja.id,
            base=teste.get('base_url'), empresas=teste.get('empresas_cadastradas'),
        )
        messages.success(
            request,
            f'ACBr API OK ({teste.get("base_url")}). '
            f'Scope: {teste.get("scope") or "—"}. '
            f'Empresas cadastradas: {teste.get("empresas_cadastradas", 0)}. '
            f'Token expira em {teste.get("expires_in") or "—"} s.',
        )
    except AcbrApiError as exc:
        _log_focus_acao('testar_falhou', loja.id, erro=str(exc))
        messages.error(request, f'ACBr API: {exc}')
    return redirect('fiscal_focus')


@login_required
@requer_acesso_fiscal
@require_POST
def fiscal_acbr_testar(request):
    loja = check_loja(request)
    _log_focus_acao('testar_acbr', loja.id)
    try:
        teste = testar_conexao_acbr()
        _log_focus_acao(
            'testar_acbr_ok', loja.id,
            base=teste.get('base_url'), empresas=teste.get('empresas_cadastradas'),
        )
        messages.success(
            request,
            f'ACBr API OK ({teste.get("base_url")}). '
            f'Scope: {teste.get("scope") or "—"}. '
            f'Empresas cadastradas: {teste.get("empresas_cadastradas", 0)}. '
            f'Token expira em {teste.get("expires_in") or "—"} s.',
        )
    except AcbrApiError as exc:
        _log_focus_acao('testar_acbr_falhou', loja.id, erro=str(exc))
        messages.error(request, f'ACBr API: {exc}')
    return redirect('fiscal_focus')


@login_required
@requer_acesso_fiscal
@require_POST
def fiscal_acbr_lib_testar(request):
    loja = check_loja(request)
    cfg = get_or_create_config(loja)
    _log_focus_acao('testar_acbr_lib', loja.id)
    form = FocusIntegracaoForm(request.POST, request.FILES, instance=cfg)
    if form.is_valid():
        cfg = form.save(commit=False)
        uploaded = form.cleaned_data.get('acbr_lib_pfx_arquivo')
        if uploaded:
            cfg.acbr_lib_pfx_path = _salvar_pfx_lib(loja, uploaded)
            cfg.certificado_status = 'valido'
        cfg.save()
    try:
        teste = testar_status_acbr_lib(cfg)
        st = teste.get('status') or {}
        _log_focus_acao('testar_acbr_lib_ok', loja.id, uf=teste.get('uf'))
        detalhe = st.get('texto') or st.get('resposta') or st
        messages.success(
            request,
            f'ACBrLib OK (UF {teste.get("uf")}, {teste.get("ambiente")}). '
            f'Resposta SEFAZ: {str(detalhe)[:400]}',
        )
    except AcbrLibError as exc:
        _log_focus_acao('testar_acbr_lib_falhou', loja.id, erro=str(exc))
        messages.error(request, f'ACBrLib: {exc}')
    return redirect('fiscal_focus')


@login_required
@requer_acesso_fiscal
@require_POST
def fiscal_focus_registrar_webhooks(request):
    loja = check_loja(request)
    _log_focus_acao('registrar_webhooks_ignorado', loja.id)
    messages.info(
        request,
        'O cadastro de gatilhos da Focus não é mais usado. A autenticação desta tela é feita na ACBr API.',
    )
    return redirect('fiscal_focus')


@login_required
@requer_acesso_fiscal
def fiscal_config(request):
    loja = check_loja(request)
    cfg = get_or_create_config(loja)
    if request.method == 'POST':
        form = FiscalConfigForm(request.POST, instance=cfg)
        if form.is_valid():
            form.save()
            if not loja.cnpj and form.cleaned_data.get('cnpj'):
                loja.cnpj = form.cleaned_data['cnpj']
                loja.save(update_fields=['cnpj'])
            messages.success(request, 'Configurações fiscais salvas.')
            return redirect('fiscal_config')
    else:
        form = FiscalConfigForm(instance=cfg)
    return render(request, 'app_pdv/fiscal/config.html', _ctx(request, loja, form=form))


@login_required
@requer_acesso_fiscal
def fiscal_matriz(request):
    loja = check_loja(request)
    regras = RegraTributaria.objects.filter(loja=loja)
    form = RegraTributariaForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        regra = form.save(commit=False)
        regra.loja = loja
        regra.save()
        messages.success(request, f'Regra "{regra.nome}" cadastrada.')
        return redirect('fiscal_matriz')
    return render(request, 'app_pdv/fiscal/matriz.html', _ctx(request, loja, regras=regras, form=form))


@login_required
@requer_acesso_fiscal
def fiscal_matriz_excluir(request, pk):
    loja = check_loja(request)
    regra = get_object_or_404(RegraTributaria, pk=pk, loja=loja)
    regra.delete()
    messages.success(request, 'Regra removida.')
    return redirect('fiscal_matriz')


@login_required
@requer_acesso_fiscal
def fiscal_produtos(request):
    loja = check_loja(request)
    produtos = Produto.objects.filter(loja=loja).select_related('dados_fiscais').order_by('nome_venda')
    origens = [p for p in produtos if getattr(p, 'dados_fiscais', None) and (p.dados_fiscais.ncm or p.dados_fiscais.cfop_venda)]
    return render(
        request, 'app_pdv/fiscal/produtos.html',
        _ctx(request, loja, produtos=produtos, origens_fiscais=origens),
    )


@login_required
@requer_acesso_fiscal
@require_POST
def fiscal_produtos_replicar(request):
    loja = check_loja(request)
    origem_id = str(request.POST.get('origem_id') or '').strip()
    destinos_ids = [v for v in request.POST.getlist('destino_ids') if str(v).isdigit()]
    if not origem_id.isdigit():
        messages.error(request, 'Selecione o produto de origem dos parâmetros fiscais.')
        return redirect('fiscal_produtos')
    origem_prod = get_object_or_404(Produto, pk=int(origem_id), loja=loja)
    origem = getattr(origem_prod, 'dados_fiscais', None)
    if not origem:
        messages.error(request, 'O produto de origem ainda não tem cadastro fiscal.')
        return redirect('fiscal_produtos')
    destinos_ids = [int(i) for i in destinos_ids if int(i) != origem_prod.id]
    if not destinos_ids:
        messages.error(request, 'Marque ao menos um produto de destino (além da origem).')
        return redirect('fiscal_produtos')
    destinos = []
    for prod in Produto.objects.filter(pk__in=destinos_ids, loja=loja):
        dados, _ = ProdutoDadosFiscais.objects.get_or_create(produto=prod)
        destinos.append(dados)
    from .produto_fiscal import replicar_dados_fiscais
    copiados = replicar_dados_fiscais(origem, destinos)
    messages.success(
        request,
        f'Parâmetros fiscais de "{origem_prod.nome_venda}" replicados para {copiados} produto(s).',
    )
    return redirect('fiscal_produtos')


@login_required
@requer_acesso_fiscal
def fiscal_produto_editar(request, produto_id):
    loja = check_loja(request)
    produto = get_object_or_404(Produto, pk=produto_id, loja=loja)
    dados, _ = ProdutoDadosFiscais.objects.get_or_create(produto=produto)
    if request.method == 'POST':
        form = ProdutoDadosFiscaisForm(request.POST, instance=dados)
        if form.is_valid():
            form.save()
            messages.success(request, f'Dados fiscais de "{produto.nome_venda}" salvos.')
            return redirect('fiscal_produtos')
    else:
        form = ProdutoDadosFiscaisForm(instance=dados)
    return render(
        request, 'app_pdv/fiscal/produto_form.html',
        _ctx(request, loja, form=form, produto=produto),
    )


def _produtos_avulsa_json(loja):
    from .nfe_cadastro import classificar_peso_produto, tipo_botijao_do_produto
    from .produto_fiscal import produto_tem_parametros_fiscais

    qs = Produto.objects.filter(loja=loja, ativo=True).select_related('dados_fiscais').order_by('nome_venda')
    out = []
    for p in qs:
        peso = classificar_peso_produto(p)
        especie = (peso or {}).get('especie') or ''
        out.append({
            'id': p.id,
            'nome': p.nome_venda,
            'codigo_barras': (p.codigo_barras or '').strip(),
            'preco': str(p.preco_venda or '0'),
            'tem_fiscal': produto_tem_parametros_fiscais(p),
            'url_fiscal': reverse('fiscal_produto_editar', args=[p.id]),
            'tipo_botijao': tipo_botijao_do_produto(p),
            'peso_especie': especie,
            'especie_gas': especie,  # cheio | vasilhame | galao
            'peso_liquido_un': float((peso or {}).get('liquido_un') or 0),
            'peso_bruto_un': float((peso or {}).get('bruto_un') or 0),
        })
    return out


def _emitir_avulsa_ctx(request, loja, form, *, itens_inicial=None, pagamentos_inicial=None, doc_origem=None):
    from .forms import FORMA_PAGAMENTO_FISCAL
    return _ctx(
        request, loja,
        form=form,
        produtos_json=json.dumps(_produtos_avulsa_json(loja)),
        formas_pagamento_json=json.dumps(list(FORMA_PAGAMENTO_FISCAL)),
        itens_inicial_json=json.dumps(itens_inicial or []),
        pagamentos_inicial_json=json.dumps(pagamentos_inicial or []),
        doc_origem=doc_origem,
    )


def _processar_emissao_avulsa(request, loja, form, *, doc_origem=None):
    if not form.is_valid():
        logging.getLogger('app_pdv.fiscal').info(
            'fiscal_emitir_avulsa form_invalid loja=%s erros=%s',
            loja.id, form.errors.as_json(),
        )
        messages.error(request, 'Corrija os campos do formulário antes de emitir.')
        return None
    try:
        itens = parse_itens_avulsa(request.POST, loja)
        total = total_itens_avulsa(itens)
        pagamentos = parse_pagamentos_avulsa(request.POST, total)
    except Exception as exc:
        messages.error(request, str(exc))
        return None
    primeiro = itens[0]
    logging.getLogger('app_pdv.fiscal').info(
        'fiscal_emitir_avulsa enviando loja=%s itens=%s', loja.id, len(itens),
    )
    try:
        doc = emitir_documento(
            loja, request.user,
            tipo='nfce',
            avulso={
                'produto': primeiro['produto'],
                'quantidade': primeiro['quantidade'],
                'preco_unitario': primeiro['preco_unitario'],
                'forma_pagamento': pagamentos[0]['forma_pagamento'] if pagamentos else '99',
                'interestadual': form.cleaned_data.get('operacao_interestadual', False),
                'valor_desconto': primeiro.get('valor_desconto') or 0,
                'valor_acrescimo': primeiro.get('valor_acrescimo') or 0,
                'cpf_destinatario': form.cleaned_data.get('cpf_destinatario') or '',
                'cnpj_destinatario': form.cleaned_data.get('cnpj_destinatario') or '',
                'nome_destinatario': form.cleaned_data.get('nome_destinatario') or '',
                'itens': itens,
                'pagamentos': pagamentos,
            },
        )
        logging.getLogger('app_pdv.fiscal').info(
            'fiscal_emitir_avulsa ok loja=%s ref=%s status=%s',
            loja.id, doc.ref, doc.status,
        )
        if doc_origem:
            from .models import DocumentoFiscalEvento
            DocumentoFiscalEvento.objects.create(
                documento=doc,
                tipo='reemissao',
                descricao=f'Reemissão editada do documento #{doc_origem.id} (ref {doc_origem.ref})',
                payload={'documento_origem_id': doc_origem.id, 'ref_origem': doc_origem.ref},
            )
        _mensagem_documento_enviado(request, doc, 'NFC-e avulsa enviada')
        return doc
    except FocusNFeError as exc:
        logging.getLogger('app_pdv.fiscal').warning(
            'fiscal_emitir_avulsa falhou loja=%s erro=%s', loja.id, exc,
        )
        messages.error(request, str(exc))
        return None


@login_required
@requer_acesso_fiscal
def fiscal_emitir_avulsa(request):
    loja = check_loja(request)
    initial = {}
    pid = request.GET.get('produto')
    itens_inicial = []
    if pid and str(pid).isdigit():
        initial['produto_id'] = str(pid)
        itens_inicial = [{'produto_id': str(pid)}]
    form = EmitirAvulsaForm(request.POST or None, loja=loja, initial=initial)
    if request.method == 'POST':
        doc = _processar_emissao_avulsa(request, loja, form)
        if doc:
            return redirect('fiscal_documento_detalhe', pk=doc.id)
        try:
            itens_inicial = [
                {
                    'produto_id': str(i['produto'].id),
                    'quantidade': i['quantidade'],
                    'preco_unitario': i['preco_unitario'],
                    'valor_desconto': i.get('valor_desconto') or 0,
                    'valor_acrescimo': i.get('valor_acrescimo') or 0,
                }
                for i in parse_itens_avulsa(request.POST, loja)
            ]
        except Exception:
            pass
    return render(
        request, 'app_pdv/fiscal/emitir_avulsa.html',
        _emitir_avulsa_ctx(request, loja, form, itens_inicial=itens_inicial),
    )


@login_required
@requer_acesso_fiscal
def fiscal_documentos(request):
    from .documentos_service import (
        cliente_documento,
        documento_status_efetivo,
        documento_status_rotulo,
        operador_documento,
        queryset_documentos_periodo,
        resolver_periodo,
        somatorio_documentos,
    )

    loja = check_loja(request)
    tipo = (request.GET.get('tipo') or '').strip()
    status = (request.GET.get('status') or '').strip()
    start, end, periodo, data_inicial, data_final = resolver_periodo(request)
    qs = queryset_documentos_periodo(loja, start=start, end=end, tipo=tipo, status=status)
    stats = somatorio_documentos(qs)
    documentos = list(qs[:500])
    for doc in documentos:
        doc.fiscal_cliente_label = cliente_documento(doc)
        doc.fiscal_operador_label = operador_documento(doc)
        doc.fiscal_status_key = documento_status_efetivo(doc)
        doc.fiscal_status_label = documento_status_rotulo(doc)
    return render(
        request,
        'app_pdv/fiscal/documentos.html',
        _ctx(
            request,
            loja,
            documentos=documentos,
            filtro_tipo=tipo,
            filtro_status=status,
            filtro_periodo=periodo,
            filtro_data_inicial=data_inicial,
            filtro_data_final=data_final,
            doc_stats=stats,
            doc_limite=500,
        ),
    )


def _nfe_dados_do_form(form, loja):
    itens = list(form.cleaned_data.get('itens') or [])
    if not itens:
        produto = get_object_or_404(Produto, pk=int(form.cleaned_data['produto_id']), loja=loja)
        preco = form.cleaned_data.get('preco_unitario') or produto.preco_venda
        itens = [{
            'produto': produto,
            'quantidade': float(form.cleaned_data['quantidade'] or 1),
            'preco_unitario': float(preco),
            'valor_desconto': float(form.cleaned_data.get('valor_desconto') or 0),
            'valor_acrescimo': float(form.cleaned_data.get('valor_acrescimo') or 0),
        }]
    produto = itens[0]['produto']
    pagamentos = list(form.cleaned_data.get('pagamentos') or [])
    forma = form.cleaned_data.get('forma_pagamento') or (pagamentos[0]['forma_pagamento'] if pagamentos else '99')
    return {
        'produto': produto,
        'quantidade': float(itens[0]['quantidade']),
        'preco_unitario': float(itens[0]['preco_unitario']),
        'itens': itens,
        'pagamentos': pagamentos,
        'natureza_operacao': form.cleaned_data['natureza_operacao'],
        'cfop': form.cleaned_data['cfop'],
        'finalidade_emissao': form.cleaned_data['finalidade_emissao'],
        'presenca_comprador': form.cleaned_data['presenca_comprador'],
        'modalidade_frete': form.cleaned_data['modalidade_frete'],
        'forma_pagamento': forma,
        'indicador_ie_destinatario': form.cleaned_data.get('indicador_ie_destinatario') or '9',
        'inscricao_estadual_destinatario': form.cleaned_data.get('inscricao_estadual_destinatario') or '',
        'valor_desconto': float(form.cleaned_data.get('valor_desconto') or 0),
        'valor_acrescimo': float(form.cleaned_data.get('valor_acrescimo') or 0),
        'cpf_destinatario': form.cleaned_data.get('cpf_destinatario') or '',
        'cnpj_destinatario': form.cleaned_data.get('cnpj_destinatario') or '',
        'nome_destinatario': form.cleaned_data.get('nome_destinatario') or '',
        'logradouro': form.cleaned_data['logradouro'],
        'numero': form.cleaned_data['numero'],
        'complemento': form.cleaned_data.get('complemento') or '',
        'bairro': form.cleaned_data['bairro'],
        'valor_frete': float(form.cleaned_data.get('valor_frete') or 0),
        'valor_ipi': float(form.cleaned_data.get('valor_ipi') or 0),
        'valor_seguro': float(form.cleaned_data.get('valor_seguro') or 0),
        'valor_outras_despesas_nota': float(form.cleaned_data.get('valor_outras_despesas') or 0),
        'quantidade_volumes': int(form.cleaned_data.get('quantidade_volumes') or 0),
        'peso_bruto': float(form.cleaned_data.get('peso_bruto') or 0),
        'peso_liquido': float(form.cleaned_data.get('peso_liquido') or 0),
        'especie_volumes': (form.cleaned_data.get('especie_volumes') or '').strip(),
        'marca_volumes': (form.cleaned_data.get('marca_volumes') or '').strip(),
        'numeracao_volumes': (form.cleaned_data.get('numeracao_volumes') or '').strip(),
        'transportador': {
            'nome': (form.cleaned_data.get('transportador_nome') or '').strip(),
            'cnpj': (form.cleaned_data.get('transportador_cnpj') or '').strip(),
            'cpf': (form.cleaned_data.get('transportador_cpf') or '').strip(),
            'inscricao_estadual': (form.cleaned_data.get('transportador_ie') or '').strip(),
            'endereco': (form.cleaned_data.get('transportador_endereco') or '').strip(),
            'municipio': (form.cleaned_data.get('transportador_municipio') or '').strip(),
            'uf': (form.cleaned_data.get('transportador_uf') or '').strip().upper()[:2],
            'placa': (form.cleaned_data.get('placa_veiculo') or '').strip().upper(),
            'uf_veiculo': (form.cleaned_data.get('uf_veiculo') or '').strip().upper()[:2],
            'codigo_antt': (form.cleaned_data.get('codigo_antt') or '').strip(),
        },
        'municipio': form.cleaned_data['municipio'],
        'uf': form.cleaned_data['uf'],
        'cep': form.cleaned_data['cep'],
        'codigo_municipio': form.cleaned_data.get('codigo_municipio') or '',
        'tributacao': form.cleaned_data.get('tributacao') or 'produto',
        'serie': form.cleaned_data.get('serie'),
    }


def _processar_emissao_nfe(request, loja, form, *, doc_origem=None):
    if not form.is_valid():
        messages.error(request, 'Corrija os campos do formulário antes de emitir.')
        return None
    try:
        doc = emitir_documento(loja, request.user, nfe_dados=_nfe_dados_do_form(form, loja))
    except FocusNFeError as exc:
        messages.error(request, str(exc))
        return None
    if doc_origem:
        from .models import DocumentoFiscalEvento
        DocumentoFiscalEvento.objects.create(
            documento=doc,
            tipo='reemissao',
            descricao=f'Reemissão editada do documento #{doc_origem.id} (ref {doc_origem.ref})',
            payload={'documento_origem_id': doc_origem.id, 'ref_origem': doc_origem.ref},
        )
    _mensagem_documento_enviado(request, doc, 'NF-e enviada')
    return doc


@login_required
@requer_acesso_fiscal
def fiscal_documento_editar(request, pk):
    loja = check_loja(request)
    doc = get_object_or_404(DocumentoFiscal, pk=pk, loja=loja)
    if doc.status not in ('erro', 'denegado'):
        messages.error(request, 'Só documentos com erro ou denegados podem ser editados e reemitidos.')
        return redirect('fiscal_documento_detalhe', pk=pk)
    if doc.tipo == 'nfe':
        return _editar_nfe(request, loja, doc)
    if doc.tipo not in ('nfce',):
        messages.error(request, 'Este tipo de documento não pode ser editado por este formulário.')
        return redirect('fiscal_documento_detalhe', pk=pk)
    dados = dados_edicao_avulsa(doc)
    initial = {
        'cpf_destinatario': dados['cpf_destinatario'],
        'cnpj_destinatario': dados['cnpj_destinatario'],
        'nome_destinatario': dados['nome_destinatario'],
        'operacao_interestadual': dados['interestadual'],
        'produto_id': dados['itens'][0]['produto_id'] if dados['itens'] else '',
    }
    form = EmitirAvulsaForm(request.POST or None, loja=loja, initial=initial)
    if request.method == 'POST':
        novo = _processar_emissao_avulsa(request, loja, form, doc_origem=doc)
        if novo:
            return redirect('fiscal_documento_detalhe', pk=novo.id)
    return render(
        request, 'app_pdv/fiscal/emitir_avulsa.html',
        _emitir_avulsa_ctx(
            request, loja, form,
            itens_inicial=dados['itens'],
            pagamentos_inicial=dados['pagamentos'],
            doc_origem=doc,
        ),
    )


def _editar_nfe(request, loja, doc):
    initial = dados_edicao_nfe(doc)
    itens_inicial = initial.pop('itens_inicial', [])
    pagamentos_inicial = initial.pop('pagamentos_inicial', [])
    form = EmitirNFeForm(request.POST or None, loja=loja, initial=initial)
    if request.method == 'POST':
        novo = _processar_emissao_nfe(request, loja, form, doc_origem=doc)
        if novo:
            return redirect('fiscal_documento_arquivo', pk=novo.id, formato='pdf')
        itens_inicial, pagamentos_inicial = _nfe_listas_do_post(request, loja)
    return render(
        request,
        'app_pdv/fiscal/emitir_nfe.html',
        _emitir_nfe_ctx(
            request, loja, form, doc_origem=doc,
            itens_inicial=itens_inicial, pagamentos_inicial=pagamentos_inicial,
        ),
    )


@login_required
@requer_acesso_fiscal
@require_POST
def fiscal_documento_reemitir(request, pk):
    loja = check_loja(request)
    doc = get_object_or_404(DocumentoFiscal, pk=pk, loja=loja)
    novo = reemitir_documento(loja, request.user, doc)
    if novo.status == 'erro':
        messages.error(request, novo.mensagem_sefaz or 'Reemissão rejeitada pela API/SEFAZ.')
    elif novo.status == 'autorizado':
        messages.success(request, f'Reemissão autorizada — ref {novo.ref}.')
    else:
        messages.info(request, f'Reemissão enviada — ref {novo.ref} ({novo.get_status_display()}).')
    return redirect('fiscal_documento_detalhe', pk=novo.id)


@login_required
@requer_acesso_fiscal
def fiscal_documento_detalhe(request, pk):
    loja = check_loja(request)
    doc = get_object_or_404(
        DocumentoFiscal.objects.select_related('produto_avulso', 'venda'),
        pk=pk, loja=loja,
    )
    from .focus_arquivos import preencher_caminhos_acbr
    preencher_caminhos_acbr(doc)
    cancel_form = CancelarDocumentoForm()
    cce_form = CartaCorrecaoForm()
    return render(
        request, 'app_pdv/fiscal/documento_detalhe.html',
        _ctx(request, loja, doc=doc, cancel_form=cancel_form, cce_form=cce_form),
    )


@login_required
@requer_acesso_fiscal
@require_POST
def fiscal_documento_cancelar(request, pk):
    loja = check_loja(request)
    doc = get_object_or_404(DocumentoFiscal, pk=pk, loja=loja)
    form = CancelarDocumentoForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Justificativa inválida (mín. 15 caracteres).')
        return redirect('fiscal_documento_detalhe', pk=pk)
    try:
        cancelar_documento(doc, form.cleaned_data['justificativa'])
        messages.success(request, 'Cancelamento enviado à SEFAZ.')
    except FocusNFeError as exc:
        messages.error(request, str(exc))
    return redirect('fiscal_documento_detalhe', pk=pk)


@login_required
@requer_acesso_fiscal
@require_POST
def fiscal_documento_cce(request, pk):
    loja = check_loja(request)
    doc = get_object_or_404(DocumentoFiscal, pk=pk, loja=loja)
    form = CartaCorrecaoForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Texto da CC-e inválido.')
        return redirect('fiscal_documento_detalhe', pk=pk)
    try:
        carta_correcao_documento(doc, form.cleaned_data['correcao'])
        messages.success(request, 'Carta de correção enviada.')
    except FocusNFeError as exc:
        messages.error(request, str(exc))
    return redirect('fiscal_documento_detalhe', pk=pk)


@login_required
@requer_acesso_fiscal
def fiscal_emitir(request):
    loja = check_loja(request)
    form = EmitirDocumentoForm(request.POST or None, initial={'tipo': 'nfce'})
    if request.method == 'POST' and form.is_valid():
        venda = None
        venda_id = form.cleaned_data.get('venda_id')
        if venda_id:
            venda = get_object_or_404(Venda, pk=venda_id, loja=loja)
        try:
            doc = emitir_documento(
                loja, request.user,
                tipo=form.cleaned_data['tipo'],
                venda=venda,
            )
            _mensagem_documento_enviado(request, doc, 'Documento enviado')
            return redirect('fiscal_documento_detalhe', pk=doc.id)
        except FocusNFeError as exc:
            messages.error(request, str(exc))
    vendas_recentes = Venda.objects.filter(loja=loja).order_by('-id')[:30]
    return render(
        request, 'app_pdv/fiscal/emitir.html',
        _ctx(request, loja, form=form, vendas_recentes=vendas_recentes),
    )


@login_required
@requer_acesso_fiscal
def fiscal_emitir_lote(request):
    loja = check_loja(request)
    form = EmitirLoteForm(request.POST or None)
    form_avulso = LoteAvulsoForm(request.POST or None, loja=loja)
    preview_vendas = []
    limite = LOTE_EMISSAO_MAX_VENDAS

    if request.method == 'POST':
        acao = request.POST.get('acao', 'preview')
        if acao == 'lote_avulso' and form_avulso.is_valid():
            produto = get_object_or_404(
                Produto, pk=int(form_avulso.cleaned_data['produto_id']), loja=loja,
            )
            preco = form_avulso.cleaned_data.get('preco_unitario') or produto.preco_venda
            try:
                lote = processar_lote_avulso_emissao(
                    loja, request.user,
                    produto=produto,
                    quantidade_total=float(form_avulso.cleaned_data['quantidade_total']),
                    quantidade_por_cupom=float(form_avulso.cleaned_data['quantidade_por_cupom']),
                    preco_unitario=float(preco),
                    desconto_unitario=float(form_avulso.cleaned_data.get('desconto_unitario') or 0),
                    forma_pagamento=form_avulso.cleaned_data['forma_pagamento'],
                )
                messages.success(
                    request,
                    f'Lote avulso #{lote.id}: {lote.total_autorizado} autorizado(s), {lote.total_erro} erro(s).',
                )
                return redirect('fiscal_lote_detalhe', pk=lote.id)
            except FocusNFeError as exc:
                messages.error(request, str(exc))
        elif acao == 'emitir':
            venda_ids = []
            for raw in request.POST.getlist('venda_ids'):
                raw = str(raw).strip()
                if raw.isdigit():
                    venda_ids.append(int(raw))
            tipo = request.POST.get('tipo') or 'nfce'
            if not venda_ids:
                messages.error(request, 'Selecione ao menos uma venda para emitir em lote.')
            else:
                from app_pdv.models import Venda
                vendas = list(
                    Venda.objects.filter(loja=loja, pk__in=venda_ids).order_by('data_venda', 'id'),
                )
                if len(vendas) > limite:
                    messages.error(request, f'Máximo de {limite} vendas por lote.')
                else:
                    lote = processar_lote_emissao(
                        loja, request.user,
                        tipo=tipo,
                        vendas=vendas,
                        filtros_meta={'observacao': f'Lote manual — {len(vendas)} venda(s)'},
                    )
                    messages.success(
                        request,
                        f'Lote #{lote.id} finalizado: {lote.total_autorizado} autorizado(s), '
                        f'{lote.total_erro} erro(s), {lote.total_ignorado} ignorado(s).',
                    )
                    return redirect('fiscal_lote_detalhe', pk=lote.id)
        elif form.is_valid():
            preview_vendas = buscar_vendas_elegiveis_lote(
                loja,
                tipo=form.cleaned_data['tipo'],
                data_de=form.cleaned_data.get('data_de'),
                data_ate=form.cleaned_data.get('data_ate'),
                venda_ids=form.cleaned_data.get('venda_ids_parsed'),
                pular_ja_emitidas=form.cleaned_data.get('pular_ja_emitidas', True),
                pular_vendas_dinheiro=form.cleaned_data.get('pular_vendas_dinheiro', False),
                limite=limite,
            )
            if not preview_vendas:
                messages.warning(request, 'Nenhuma venda elegível encontrada para os filtros informados.')
            else:
                messages.info(
                    request,
                    f'{len(preview_vendas)} venda(s) elegível(eis). Revise a lista e confirme a emissão.',
                )

    lotes_recentes = LoteEmissaoFiscal.objects.filter(loja=loja)[:15]
    return render(
        request,
        'app_pdv/fiscal/emitir_lote.html',
        _ctx(
            request,
            loja,
            form=form,
            form_avulso=form_avulso,
            preview_vendas=preview_vendas,
            limite_lote=limite,
            lotes_recentes=lotes_recentes,
        ),
    )


@login_required
@requer_acesso_fiscal
def fiscal_lote_detalhe(request, pk):
    loja = check_loja(request)
    lote = get_object_or_404(
        LoteEmissaoFiscal.objects.prefetch_related('itens__venda', 'itens__documento', 'itens__produto'),
        pk=pk,
        loja=loja,
    )
    return render(
        request,
        'app_pdv/fiscal/lote_detalhe.html',
        _ctx(request, loja, lote=lote),
    )


@login_required
@requer_acesso_fiscal
def fiscal_webhooks(request):
    loja = check_loja(request)
    logs = FiscalWebhookLog.objects.filter(loja=loja).select_related('documento')[:150]
    return render(request, 'app_pdv/fiscal/webhooks.html', _ctx(request, loja, logs=logs))


@login_required
@requer_acesso_fiscal
def fiscal_contingencia(request):
    loja = check_loja(request)
    cfg = get_or_create_config(loja)
    if request.method == 'POST':
        form = ContingenciaForm(request.POST, instance=cfg)
        if form.is_valid():
            obj = form.save(commit=False)
            if obj.contingencia_ativa and not cfg.contingencia_inicio:
                obj.contingencia_inicio = timezone.now()
            if not obj.contingencia_ativa:
                obj.contingencia_inicio = None
            obj.save()
            messages.success(request, 'Contingência atualizada.')
            return redirect('fiscal_contingencia')
    else:
        form = ContingenciaForm(instance=cfg)
    return render(request, 'app_pdv/fiscal/contingencia.html', _ctx(request, loja, form=form))


@login_required
@requer_acesso_fiscal
def fiscal_documento_arquivo(request, pk, formato):
    """Proxy autenticado para XML/DANFE na Focus (PDF ou HTML DANFCE)."""
    loja = check_loja(request)
    doc = get_object_or_404(DocumentoFiscal, pk=pk, loja=loja)
    cfg = get_or_create_config(loja)
    from .focus_arquivos import id_documento_acbr, obter_conteudo_documento, preencher_caminhos_acbr

    if formato not in ('xml', 'pdf'):
        return HttpResponse(status=404)
    preencher_caminhos_acbr(doc)
    usa_acbr = bool(id_documento_acbr(doc) or (doc.caminho_xml or '').startswith('acbr:'))
    caminho_local = ((doc.caminho_xml if formato == 'xml' else doc.caminho_pdf) or doc.caminho_xml or '').strip()
    usa_local = bool(caminho_local) and not caminho_local.startswith(('http://', 'https://', 'acbr:'))
    usa_lib = (getattr(cfg, 'provedor_emissao', '') or '') == 'lib'
    if not usa_acbr and not usa_local and not usa_lib and not cfg.focus_token:
        messages.error(request, 'Credenciais da API fiscal não configuradas.')
        return redirect('fiscal_documento_detalhe', pk=pk)
    conteudo, content_type, fname = obter_conteudo_documento(cfg, doc, formato=formato, refresh=True)
    if not conteudo:
        messages.error(request, 'Arquivo não disponível para este documento.')
        return redirect('fiscal_documento_detalhe', pk=pk)
    response = HttpResponse(conteudo, content_type=content_type)
    response['Content-Disposition'] = f'inline; filename="{fname}"'
    return response


@login_required
@requer_acesso_fiscal
def fiscal_arquivos(request):
    loja = check_loja(request)
    docs = list(
        DocumentoFiscal.objects.filter(loja=loja, status='autorizado').order_by('-criado_em')[:100]
    )
    from .focus_arquivos import preencher_caminhos_acbr
    for doc in docs:
        preencher_caminhos_acbr(doc)
    return render(request, 'app_pdv/fiscal/arquivos.html', _ctx(request, loja, documentos=docs))


def _redirect_contabilidade(mes_ref: str = ''):
    from django.urls import reverse

    url = reverse('fiscal_contabilidade')
    if mes_ref:
        url = f'{url}?mes={mes_ref}'
    return redirect(url)


def _parse_mes_referencia(mes_ref: str) -> tuple[int, int] | None:
    try:
        ano, mes = [int(x) for x in (mes_ref or '').split('-', 1)]
        if 1 <= mes <= 12:
            return ano, mes
    except (ValueError, IndexError):
        pass
    return None


@login_required
@requer_acesso_fiscal
def fiscal_contabilidade_baixar(request):
    """Download do ZIP via GET (evita falha silenciosa de validação do form POST)."""
    loja = check_loja(request)
    cfg = get_or_create_config(loja)
    parsed = _parse_mes_referencia(request.GET.get('mes', ''))
    if not parsed:
        messages.error(request, 'Informe o mês no formato AAAA-MM.')
        return _redirect_contabilidade()
    ano, mes = parsed
    from .contabilidade_service import montar_zip_contabilidade

    zip_bytes, nome = montar_zip_contabilidade(loja, cfg, ano=ano, mes=mes)
    response = HttpResponse(zip_bytes, content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="{nome}"'
    return response


@login_required
@requer_acesso_fiscal
def fiscal_contabilidade(request):
    loja = check_loja(request)
    cfg = get_or_create_config(loja)
    hoje = timezone.localdate()
    initial = {
        'mes_referencia': hoje.strftime('%Y-%m'),
        'email_destino': cfg.email_contabilidade or cfg.email_envio_xml or '',
        'whatsapp_destino': cfg.whatsapp_contabilidade or '',
    }
    mes_ref_atual = (
        request.GET.get('mes', '').strip()
        or (request.POST.get('mes_referencia') if request.method == 'POST' else '')
        or initial['mes_referencia']
    )
    initial['mes_referencia'] = mes_ref_atual
    form = ContabilidadePeriodoForm(request.POST or None, initial=initial)
    stats = None
    parsed_atual = _parse_mes_referencia(mes_ref_atual)
    whatsapp_link = None
    if request.method != 'POST':
        whatsapp_link = request.session.pop('fiscal_contabilidade_wa', None)
    if parsed_atual:
        from .contabilidade_service import resumo_contabilidade
        stats = resumo_contabilidade(loja, ano=parsed_atual[0], mes=parsed_atual[1])

    if request.method == 'POST':
        acao = request.POST.get('acao', 'atualizar')
        mes_ref = request.POST.get('mes_referencia', '').strip() or initial['mes_referencia']
        parsed = _parse_mes_referencia(mes_ref)
        if not parsed:
            messages.error(request, 'Mês de referência inválido.')
            return _redirect_contabilidade()
        ano, mes = parsed
        from .contabilidade_service import (
            enviar_zip_por_email,
            montar_zip_contabilidade,
            resumo_contabilidade,
        )

        stats = resumo_contabilidade(loja, ano=ano, mes=mes)
        if acao == 'atualizar':
            messages.info(request, f'{stats["autorizados"]} documento(s) autorizado(s) no período.')
            return _redirect_contabilidade(mes_ref)
        if acao == 'email':
            dest = (request.POST.get('email_destino') or '').strip() or cfg.email_contabilidade
            if not dest:
                messages.error(request, 'Informe o e-mail da contabilidade.')
                return _redirect_contabilidade(mes_ref)
            zip_bytes, nome = montar_zip_contabilidade(loja, cfg, ano=ano, mes=mes)
            try:
                enviar_zip_por_email(
                    dest,
                    f'Pacote fiscal {mes:02d}/{ano} — {loja.nome}',
                    f'Segue ZIP com XMLs/PDFs autorizados em {mes:02d}/{ano}.',
                    zip_bytes,
                    nome,
                )
                cfg.email_contabilidade = dest
                cfg.save(update_fields=['email_contabilidade', 'atualizado_em'])
                messages.success(request, f'Pacote enviado para {dest}.')
            except Exception as exc:
                messages.error(request, f'Falha ao enviar e-mail: {exc}')
            return _redirect_contabilidade(mes_ref)
        if acao == 'whatsapp':
            from app_pdv.whatsapp_service import gerar_link_whatsapp

            tel = (request.POST.get('whatsapp_destino') or '').strip() or cfg.whatsapp_contabilidade
            if not tel:
                messages.error(request, 'Informe o WhatsApp da contabilidade.')
                return _redirect_contabilidade(mes_ref)
            msg = (
                f'Pacote fiscal {mes:02d}/{ano} — {stats["autorizados"]} NFC-e/NF-e autorizadas. '
                f'Baixe o ZIP em Oneira > Fiscal > Contabilidade e anexe aqui.'
            )
            cfg.whatsapp_contabilidade = tel
            cfg.save(update_fields=['whatsapp_contabilidade', 'atualizado_em'])
            link = gerar_link_whatsapp(tel, msg)
            if not link:
                messages.error(request, 'Número de WhatsApp inválido. Use DDD + número (ex.: 5511999999999).')
                return _redirect_contabilidade(mes_ref)
            request.session['fiscal_contabilidade_wa'] = link
            request.session.modified = True
            messages.info(request, 'Clique em «Abrir WhatsApp» no topo se a conversa não abrir sozinha.')
            return _redirect_contabilidade(mes_ref)
    return render(
        request,
        'app_pdv/fiscal/contabilidade.html',
        _ctx(
            request,
            loja,
            form=form,
            stats=stats,
            whatsapp_link=whatsapp_link,
            fiscal_config=cfg,
            mes_referencia=mes_ref_atual,
        ),
    )


@login_required
@requer_acesso_fiscal
def fiscal_venda_preview(request, venda_id):
    """Resumo da venda para modal no lote fiscal (mesmo layout da nota do histórico)."""
    from decimal import Decimal

    loja = check_loja(request)
    venda = get_object_or_404(Venda, pk=venda_id, loja=loja)
    itens = ItemVenda.objects.filter(venda=venda).select_related('produto', 'produto__item_estoque')
    liquidacoes = list(venda.liquidacoes.all())
    subtotal_consumo = sum(
        (item.quantidade * item.preco_unitario for item in itens),
        Decimal('0'),
    )
    ctx = {
        'venda': venda,
        'itens': itens,
        'liquidacoes': liquidacoes,
        'subtotal_consumo': subtotal_consumo,
        'modo_taxa_servico': loja_usa_taxa_servico(loja),
    }
    return render(request, 'app_pdv/fiscal/partials/venda_resumo_modal.html', ctx)


@login_required
@requer_acesso_fiscal
def fiscal_relatorios(request):
    loja = check_loja(request)
    from .relatorio_service import RELATORIOS_FISCAIS

    return render(
        request,
        'app_pdv/fiscal/relatorios.html',
        _ctx(request, loja, relatorios=RELATORIOS_FISCAIS),
    )


@login_required
@requer_acesso_fiscal
def fiscal_relatorio(request, slug):
    from datetime import datetime

    loja = check_loja(request)
    from .relatorio_service import RELATORIOS_FISCAIS, gerar_relatorio

    slugs = {s for s, _, _ in RELATORIOS_FISCAIS}
    if slug not in slugs:
        messages.error(request, 'Relatório não encontrado.')
        return redirect('fiscal_relatorios')

    data_de = data_ate = None
    de_raw = request.GET.get('de', '')
    ate_raw = request.GET.get('ate', '')
    if de_raw:
        try:
            data_de = datetime.strptime(de_raw, '%Y-%m-%d').date()
        except ValueError:
            messages.error(request, 'Data inicial inválida.')
    if ate_raw:
        try:
            data_ate = datetime.strptime(ate_raw, '%Y-%m-%d').date()
        except ValueError:
            messages.error(request, 'Data final inválida.')

    ctx = gerar_relatorio(loja, slug, data_de=data_de, data_ate=data_ate)
    if slug in ('sped-efd', 'sintegra') and request.GET.get('download') == '1':
        texto = ctx.get('arquivo_texto', '')
        nome = ctx.get('nome_arquivo', f'{slug}.txt')
        response = HttpResponse(texto, content_type='text/plain; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{nome}"'
        return response

    return render(
        request,
        'app_pdv/fiscal/relatorio_detalhe.html',
        _ctx(request, loja, **ctx),
    )


@login_required
@requer_acesso_fiscal
@require_POST
def fiscal_natureza_criar(request):
    loja = check_loja(request)
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'erro': 'JSON inválido.'}, status=400)
    from .natureza_service import criar_natureza_loja

    try:
        obj = criar_natureza_loja(
            loja,
            cfop=data.get('cfop') or '',
            descricao=data.get('descricao') or '',
            tributacao=data.get('tributacao') or 'produto',
        )
    except ValueError as exc:
        return JsonResponse({'erro': str(exc)}, status=400)
    return JsonResponse({
        'ok': True,
        'cfop': obj.cfop,
        'descricao': obj.descricao,
        'label': f'{obj.cfop} — {obj.descricao}',
        'id': obj.id,
        'tributacao': obj.tributacao,
    })


_CADASTRO_TIPOS = ('destinatario', 'transportador', 'volumes', 'totais', 'natureza')


def _cadastro_model(tipo: str):
    from .models import (
        NaturezaOperacaoFiscal,
        NfeCadastroDestinatario,
        NfeCadastroTotais,
        NfeCadastroTransportador,
        NfeCadastroVolumes,
    )
    return {
        'destinatario': NfeCadastroDestinatario,
        'transportador': NfeCadastroTransportador,
        'volumes': NfeCadastroVolumes,
        'totais': NfeCadastroTotais,
        'natureza': NaturezaOperacaoFiscal,
    }.get(tipo)


def _cadastro_salvar(loja, tipo: str, data: dict, *, obj=None):
    from decimal import Decimal, InvalidOperation

    from .nfe_cadastro import (
        destinatario_to_dict,
        totais_to_dict,
        transportador_to_dict,
        volumes_to_dict,
    )
    from .natureza_service import criar_natureza_loja

    def _dec(chave, default='0'):
        raw = str(data.get(chave) if data.get(chave) not in (None, '') else default).replace(',', '.')
        try:
            return Decimal(raw)
        except (InvalidOperation, TypeError):
            return Decimal(default)

    if tipo == 'natureza':
        if obj is None:
            obj = criar_natureza_loja(
                loja,
                cfop=data.get('cfop') or '',
                descricao=data.get('descricao') or '',
                tributacao=data.get('tributacao') or 'produto',
            )
        else:
            obj.cfop = ''.join(c for c in str(data.get('cfop') or obj.cfop) if c.isdigit())[:4]
            obj.descricao = (data.get('descricao') or obj.descricao or '')[:120]
            obj.tributacao = data.get('tributacao') or obj.tributacao or 'produto'
            obj.save()
        return {
            'id': obj.id, 'cfop': obj.cfop, 'descricao': obj.descricao,
            'tributacao': obj.tributacao, 'rotulo': f'{obj.cfop} — {obj.descricao}',
        }

    Model = _cadastro_model(tipo)
    if Model is None:
        raise ValueError('Tipo de cadastro inválido.')
    campos = {
        'destinatario': [
            'apelido', 'nome', 'cnpj', 'cpf', 'indicador_ie', 'inscricao_estadual',
            'cep', 'logradouro', 'numero', 'complemento', 'bairro', 'municipio',
            'uf', 'codigo_municipio', 'telefone',
        ],
        'transportador': [
            'apelido', 'nome', 'cnpj', 'cpf', 'inscricao_estadual', 'endereco',
            'municipio', 'uf', 'placa', 'uf_veiculo', 'codigo_antt', 'modalidade_frete',
        ],
        'volumes': ['apelido', 'quantidade', 'especie', 'marca', 'numeracao'],
        'totais': [
            'apelido', 'valor_ipi', 'valor_frete', 'valor_seguro',
            'valor_desconto', 'valor_outras_despesas',
        ],
    }[tipo]
    if obj is None:
        obj = Model(loja=loja)
    for campo in campos:
        if campo.startswith('valor_'):
            setattr(obj, campo, _dec(campo))
        elif campo == 'quantidade':
            try:
                setattr(obj, campo, max(int(data.get(campo) or 0), 0))
            except (TypeError, ValueError):
                setattr(obj, campo, 0)
        elif campo == 'eh_emitente':
            continue
        else:
            val = data.get(campo)
            if val is None:
                continue
            setattr(obj, campo, str(val).strip())
    if tipo == 'destinatario' and not (obj.nome or '').strip():
        raise ValueError('Informe o nome / razão social do destinatário.')
    if tipo == 'transportador':
        obj.eh_emitente = bool(data.get('eh_emitente'))
        if data.get('eh_emitente'):
            from .nfe_cadastro import transportador_da_loja
            base = transportador_da_loja(loja, apelido=(obj.apelido or 'Própria loja'))
            for k, v in base.items():
                if k == 'apelido' and obj.apelido:
                    continue
                setattr(obj, k, v)
    if tipo == 'totais' and not (obj.apelido or '').strip():
        obj.apelido = 'Padrão'
    obj.save()
    if tipo == 'destinatario':
        return destinatario_to_dict(obj)
    if tipo == 'transportador':
        return transportador_to_dict(obj)
    if tipo == 'volumes':
        return volumes_to_dict(obj)
    return totais_to_dict(obj)


@login_required
@requer_acesso_fiscal
def fiscal_cadastro(request):
    loja = check_loja(request)
    from .nfe_cadastro import listar_cadastros
    from .nfe_catalog import PERFIL_TRIBUTACAO_NFE, MODALIDADE_FRETE_NFE

    return render(
        request,
        'app_pdv/fiscal/cadastro_nfe.html',
        _ctx(
            request,
            loja,
            destinatarios=listar_cadastros(loja, 'destinatario'),
            transportadores=listar_cadastros(loja, 'transportador'),
            volumes_lista=listar_cadastros(loja, 'volumes'),
            totais_lista=listar_cadastros(loja, 'totais'),
            naturezas=listar_cadastros(loja, 'natureza'),
            tributacao_choices=PERFIL_TRIBUTACAO_NFE,
            frete_choices=MODALIDADE_FRETE_NFE,
            fiscal_nav_ativa='cadastro',
        ),
    )


@login_required
@requer_acesso_fiscal
@require_http_methods(['GET', 'POST'])
def fiscal_cadastro_api(request, tipo):
    loja = check_loja(request)
    tipo = (tipo or '').strip().lower()
    if tipo not in _CADASTRO_TIPOS:
        return JsonResponse({'erro': 'Tipo inválido.'}, status=400)
    from .nfe_cadastro import listar_cadastros

    if request.method == 'GET':
        return JsonResponse({'itens': listar_cadastros(loja, tipo)})
    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'erro': 'JSON inválido.'}, status=400)
    try:
        item = _cadastro_salvar(loja, tipo, data)
    except ValueError as exc:
        return JsonResponse({'erro': str(exc)}, status=400)
    except Exception as exc:
        logger.exception('fiscal_cadastro_api create tipo=%s', tipo)
        return JsonResponse({'erro': str(exc)}, status=400)
    return JsonResponse({'ok': True, 'item': item})


@login_required
@requer_acesso_fiscal
@require_http_methods(['GET', 'PUT', 'PATCH', 'DELETE'])
def fiscal_cadastro_api_item(request, tipo, pk):
    loja = check_loja(request)
    tipo = (tipo or '').strip().lower()
    if tipo not in _CADASTRO_TIPOS:
        return JsonResponse({'erro': 'Tipo inválido.'}, status=400)
    Model = _cadastro_model(tipo)
    obj = get_object_or_404(Model, pk=pk, loja=loja)
    from .nfe_cadastro import (
        destinatario_to_dict,
        totais_to_dict,
        transportador_to_dict,
        volumes_to_dict,
    )

    if request.method == 'GET':
        if tipo == 'destinatario':
            return JsonResponse({'item': destinatario_to_dict(obj)})
        if tipo == 'transportador':
            return JsonResponse({'item': transportador_to_dict(obj)})
        if tipo == 'volumes':
            return JsonResponse({'item': volumes_to_dict(obj)})
        if tipo == 'totais':
            return JsonResponse({'item': totais_to_dict(obj)})
        return JsonResponse({
            'item': {
                'id': obj.id, 'cfop': obj.cfop, 'descricao': obj.descricao,
                'tributacao': obj.tributacao, 'rotulo': f'{obj.cfop} — {obj.descricao}',
            },
        })
    if request.method == 'DELETE':
        obj.delete()
        return JsonResponse({'ok': True})
    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'erro': 'JSON inválido.'}, status=400)
    try:
        item = _cadastro_salvar(loja, tipo, data, obj=obj)
    except ValueError as exc:
        return JsonResponse({'erro': str(exc)}, status=400)
    return JsonResponse({'ok': True, 'item': item})


def _nfe_listas_do_post(request, loja):
    itens_inicial = []
    pagamentos_inicial = []
    try:
        itens_inicial = [
            {
                'produto_id': str(i['produto'].id),
                'quantidade': i['quantidade'],
                'preco_unitario': i['preco_unitario'],
                'valor_desconto': i.get('valor_desconto') or 0,
                'valor_acrescimo': i.get('valor_acrescimo') or 0,
            }
            for i in parse_itens_avulsa(request.POST, loja)
        ]
    except Exception:
        pass
    formas = request.POST.getlist('pag_forma')
    valores = request.POST.getlist('pag_valor')
    for i, forma in enumerate(formas):
        if not str(forma).strip():
            continue
        pagamentos_inicial.append({
            'forma_pagamento': str(forma).zfill(2)[:2],
            'valor_pagamento': valores[i] if i < len(valores) else '',
        })
    return itens_inicial, pagamentos_inicial


def _emitente_nfe_json(loja) -> dict:
    cfg = get_or_create_config(loja)
    end_partes = [p for p in (cfg.logradouro or '', cfg.numero or '') if p]
    return {
        'nome': (cfg.razao_social or loja.nome or '').strip(),
        'cnpj': ''.join(c for c in str(cfg.cnpj or '') if c.isdigit()),
        'cpf': '',
        'inscricao_estadual': (cfg.inscricao_estadual or '').strip(),
        'endereco': ', '.join(end_partes) + ((' — ' + cfg.complemento) if cfg.complemento else ''),
        'municipio': (cfg.municipio or '').strip(),
        'uf': (cfg.uf or '').strip()[:2].upper(),
    }


def _emitir_nfe_ctx(request, loja, form, *, doc_origem=None, itens_inicial=None, pagamentos_inicial=None):
    from .forms import FORMA_PAGAMENTO_FISCAL
    return _ctx(
        request, loja,
        form=form,
        doc_origem=doc_origem,
        fiscal_nav_ativa='nfe',
        produtos_json=json.dumps(_produtos_avulsa_json(loja)),
        formas_pagamento_json=json.dumps(list(FORMA_PAGAMENTO_FISCAL)),
        itens_inicial_json=json.dumps(itens_inicial or []),
        pagamentos_inicial_json=json.dumps(pagamentos_inicial or []),
        emitente_json=json.dumps(_emitente_nfe_json(loja)),
        loja_revenda_gas=(getattr(loja, 'segmento', '') or '') == 'revenda_gas',
        consulta_cnpj_url=reverse('fiscal_api_consulta_cnpj'),
    )


@login_required
@requer_acesso_fiscal
def fiscal_emitir_nfe(request):
    loja = check_loja(request)
    copiar_id = (request.GET.get('copiar') or '').strip()
    itens_inicial, pagamentos_inicial = [], []
    initial = None
    if request.method == 'GET' and copiar_id.isdigit():
        origem = DocumentoFiscal.objects.filter(pk=int(copiar_id), loja=loja, tipo='nfe').first()
        if origem:
            initial = dados_edicao_nfe(origem)
            itens_inicial = initial.pop('itens_inicial', [])
            pagamentos_inicial = initial.pop('pagamentos_inicial', [])
            messages.info(request, f'Dados da NF-e #{origem.numero or origem.id} copiados — revise e emita uma nova nota.')
        else:
            messages.error(request, 'Só é possível copiar documentos do tipo NF-e desta loja.')
    form = EmitirNFeForm(request.POST or None, loja=loja, initial=initial)
    if request.method == 'POST':
        doc = _processar_emissao_nfe(request, loja, form)
        if doc:
            return redirect('fiscal_documento_arquivo', pk=doc.id, formato='pdf')
        itens_inicial, pagamentos_inicial = _nfe_listas_do_post(request, loja)
    return render(
        request,
        'app_pdv/fiscal/emitir_nfe.html',
        _emitir_nfe_ctx(
            request, loja, form,
            itens_inicial=itens_inicial, pagamentos_inicial=pagamentos_inicial,
        ),
    )


@login_required
@requer_acesso_fiscal
def fiscal_reforma(request):
    loja = check_loja(request)
    regras = RegraTributaria.objects.filter(loja=loja).order_by('nome')
    return render(request, 'app_pdv/fiscal/reforma.html', _ctx(request, loja, regras=regras))


@login_required
@requer_acesso_fiscal
def fiscal_inutilizacao(request):
    loja = check_loja(request)
    itens = InutilizacaoNumeracao.objects.filter(loja=loja)[:50]
    form = InutilizacaoForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        obj = form.save(commit=False)
        obj.loja = loja
        obj.criado_por = request.user
        obj.ref = f'inut-{loja.id}-{timezone.now().strftime("%Y%m%d%H%M%S")}'
        obj.status = 'registrado_local'
        obj.mensagem = 'Inutilização registrada. Consulte em Documentos (status Inutilizado).'
        obj.save()
        # Espelha cada número inutilizado em DocumentoFiscal para a listagem.
        modelo = str(obj.modelo or '65')
        tipo_doc = 'nfe' if modelo in ('55', 'nfe') else 'nfce'
        n_ini = int(obj.numero_inicial)
        n_fim = int(obj.numero_final)
        if n_fim < n_ini:
            n_ini, n_fim = n_fim, n_ini
        criados = 0
        for num in range(n_ini, min(n_fim, n_ini + 200) + 1):
            ref = f'inut-{loja.id}-{modelo}-s{obj.serie}-n{num}'
            _, created = DocumentoFiscal.objects.get_or_create(
                loja=loja,
                ref=ref,
                defaults={
                    'tipo': tipo_doc,
                    'status': 'inutilizado',
                    'numero': str(num),
                    'serie': str(obj.serie),
                    'mensagem_sefaz': (obj.justificativa or '')[:500],
                    'motivo_cancelamento': '',
                    'valor_total': 0,
                    'criado_por': request.user,
                    'payload_envio': {
                        'inutilizacao_id': obj.id,
                        'modelo': modelo,
                        'serie': obj.serie,
                        'numero': num,
                        'justificativa': obj.justificativa,
                    },
                    'payload_retorno': {'status': 'inutilizado'},
                },
            )
            if created:
                criados += 1
            else:
                DocumentoFiscal.objects.filter(loja=loja, ref=ref).exclude(
                    status='inutilizado',
                ).update(status='inutilizado', mensagem_sefaz=(obj.justificativa or '')[:500])
        messages.success(
            request,
            f'Inutilização registrada ({criados} número(s) em Documentos como Inutilizado).',
        )
        return redirect('fiscal_inutilizacao')
    return render(
        request, 'app_pdv/fiscal/inutilizacao.html',
        _ctx(request, loja, form=form, itens=itens),
    )


@login_required
@requer_acesso_fiscal
def fiscal_manifestacao(request):
    loja = check_loja(request)
    recebidas = NFeRecebida.objects.filter(loja=loja)[:100]
    return render(request, 'app_pdv/fiscal/manifestacao.html', _ctx(request, loja, recebidas=recebidas))


@login_required
@requer_acesso_fiscal
@require_POST
def fiscal_manifestar(request, pk):
    loja = check_loja(request)
    nfe = get_object_or_404(NFeRecebida, pk=pk, loja=loja)
    form = ManifestacaoForm(request.POST)
    if form.is_valid():
        nfe.manifestacao = form.cleaned_data['manifestacao']
        nfe.manifestacao_em = timezone.now()
        nfe.situacao = 'manifestada'
        nfe.save(update_fields=['manifestacao', 'manifestacao_em', 'situacao'])
        messages.success(request, 'Manifestação registrada (envio Focus quando configurado).')
    return redirect('fiscal_manifestacao')


@csrf_exempt
@require_POST
def fiscal_webhook_focus(request):
    """Pilar 4 — endpoint público para gatilhos Focus NFe."""
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'status': 'erro', 'mensagem': 'JSON inválido'}, status=400)

    headers = {k: v for k, v in request.headers.items() if k.lower().startswith(('x-', 'content-', 'authorization'))}
    cnpj = ''.join(c for c in str(payload.get('cnpj_emitente') or '') if c.isdigit())
    loja = None
    if cnpj:
        from app_pdv.models import Loja
        for candidate in Loja.objects.filter(fiscal_habilitado=True):
            digits = ''.join(c for c in (candidate.cnpj or '') if c.isdigit())
            if digits == cnpj:
                loja = candidate
                break
            cfg = getattr(candidate, 'fiscal_config', None)
            if cfg and ''.join(c for c in (cfg.cnpj or '') if c.isdigit()) == cnpj:
                loja = candidate
                break

    log = processar_webhook(payload, headers=headers, loja=loja)
    return JsonResponse({'status': 'ok', 'log_id': log.id, 'processado': log.processado})


@login_required
@requer_acesso_fiscal
@require_http_methods(['GET', 'POST'])
def fiscal_consulta_cnpj(request):
    """Rota oculta /consultacnpj — sem item no menu fiscal."""
    from .acbr_cnpj import PROVEDORES, consultar, montar_ficha

    loja = check_loja(request)
    cnpj = request.POST.get('cnpj') or request.GET.get('cnpj') or ''
    try:
        provedor = int(request.POST.get('provedor') or request.GET.get('provedor') or 1)
    except (TypeError, ValueError):
        provedor = 1
    resultado = None
    if request.method == 'POST':
        try:
            bruto = consultar(cnpj, provedor)
            resultado = montar_ficha(bruto)
        except AcbrLibError as exc:
            messages.error(request, str(exc))
        except Exception as exc:
            logger.exception('consulta_cnpj')
            messages.error(request, f'Falha na consulta CNPJ: {exc}')
    return render(request, 'app_pdv/fiscal/consulta_cnpj.html', _ctx(
        request, loja,
        cnpj=cnpj,
        provedor=provedor,
        provedores=PROVEDORES,
        resultado=resultado,
    ))


@login_required
@requer_acesso_fiscal
@require_http_methods(['GET', 'POST'])
def fiscal_api_consulta_cnpj(request):
    """JSON para autofill na NF-e/Cadastro — tenta provedores ACBr em sequência."""
    from .acbr_cnpj import PROVEDORES, consultar, montar_ficha

    check_loja(request)
    if request.method == 'POST':
        try:
            body = json.loads(request.body or '{}')
        except json.JSONDecodeError:
            body = {}
        cnpj = body.get('cnpj') or request.POST.get('cnpj') or ''
        provedor_pref = body.get('provedor') or request.POST.get('provedor')
    else:
        cnpj = request.GET.get('cnpj') or ''
        provedor_pref = request.GET.get('provedor')
    digitos = ''.join(c for c in str(cnpj) if c.isdigit())
    if len(digitos) != 14:
        return JsonResponse({'ok': False, 'erro': 'Informe um CNPJ com 14 dígitos.'}, status=400)

    ordem = []
    if provedor_pref not in (None, ''):
        try:
            ordem.append(int(provedor_pref))
        except (TypeError, ValueError):
            pass
    for codigo, _nome in PROVEDORES:
        if codigo not in ordem:
            ordem.append(codigo)

    ultimo_erro = 'Falha na consulta CNPJ.'
    for provedor in ordem:
        try:
            bruto = consultar(digitos, provedor)
            ficha = montar_ficha(bruto)
            dados = bruto.get('dados') or {}
            return JsonResponse({
                'ok': True,
                'provedor': provedor,
                'provedor_nome': ficha.get('provedor_nome') or dict(PROVEDORES).get(provedor, ''),
                'cnpj': digitos,
                'nome': ficha.get('razao') or '',
                'fantasia': ficha.get('fantasia') or '',
                'inscricao_estadual': ficha.get('ie') or dados.get('InscricaoEstadual') or '',
                'logradouro': dados.get('Endereco') or '',
                'numero': dados.get('Numero') or '',
                'complemento': dados.get('Complemento') or '',
                'bairro': dados.get('Bairro') or '',
                'municipio': dados.get('Cidade') or '',
                'uf': (dados.get('UF') or '')[:2].upper(),
                'cep': ''.join(c for c in str(dados.get('CEP') or '') if c.isdigit()),
                'telefone': ficha.get('telefone') or '',
                'indicador_ie': '1' if (ficha.get('ie') or '').strip() else '9',
            })
        except AcbrLibError as exc:
            ultimo_erro = str(exc)
        except Exception as exc:
            logger.exception('fiscal_api_consulta_cnpj provedor=%s', provedor)
            ultimo_erro = str(exc)
    return JsonResponse({'ok': False, 'erro': ultimo_erro}, status=502)
