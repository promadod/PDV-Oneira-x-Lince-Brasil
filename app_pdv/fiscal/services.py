"""Serviços de emissão / tributação / webhooks."""
from __future__ import annotations

import copy
import logging
import uuid
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

from .focus_client import FocusNFeError, client_from_config
from .focus_payload import montar_payload_emissao
from .models import (
    DocumentoFiscal,
    DocumentoFiscalEvento,
    FiscalConfig,
    FiscalWebhookLog,
    LoteEmissaoFiscal,
    LoteEmissaoFiscalItem,
    ProdutoDadosFiscais,
    RegraTributaria,
)

LOTE_EMISSAO_MAX_VENDAS = 50
_STATUS_VENDA_FATURADA = ('FINALIZADO', 'RETIRADO_NA_LOJA')
_DOC_BLOQUEIA_REEMISSAO = ('autorizado', 'processando')


def get_or_create_config(loja) -> FiscalConfig:
    cfg, _ = FiscalConfig.objects.get_or_create(
        loja=loja,
        defaults={
            'cnpj': (loja.cnpj or '').strip(),
            'nome_fantasia': loja.marca_pdv_exibicao() if hasattr(loja, 'marca_pdv_exibicao') else loja.nome,
            'razao_social': loja.nome,
        },
    )
    return cfg


def resolver_regra(loja, ncm='', uf_destino='', operacao='venda') -> RegraTributaria | None:
    qs = RegraTributaria.objects.filter(loja=loja, ativa=True, operacao=operacao)
    if ncm:
        especifica = qs.filter(ncm=ncm).first()
        if especifica:
            if not especifica.uf_destino or especifica.uf_destino.upper() == (uf_destino or '').upper():
                return especifica
    if uf_destino:
        por_uf = qs.filter(ncm='', uf_destino__iexact=uf_destino).first()
        if por_uf:
            return por_uf
    return qs.filter(ncm='', uf_destino='').first()


def montar_snapshot_itens(loja, venda) -> dict:
    itens = []
    from app_pdv.models import ItemVenda
    for item in ItemVenda.objects.filter(venda=venda).select_related('produto'):
        dados = None
        try:
            dados = item.produto.dados_fiscais
        except ProdutoDadosFiscais.DoesNotExist:
            dados = None
        ncm = dados.ncm if dados else ''
        regra = resolver_regra(loja, ncm=ncm, operacao='venda')
        itens.append({
            'produto_id': item.produto_id,
            'nome': item.produto.nome_venda,
            'quantidade': str(item.quantidade),
            'preco_unitario': str(item.preco_unitario),
            'ncm': ncm,
            'cfop': regra.cfop if regra else '5102',
            'csosn': regra.csosn if regra else '102',
            'cst_icms': regra.cst_icms if regra else '',
            'origem': dados.origem if dados else '0',
            'aliquota_icms': str(regra.aliquota_icms) if regra else '0',
            'aliquota_pis': str(regra.aliquota_pis) if regra else '0',
            'aliquota_cofins': str(regra.aliquota_cofins) if regra else '0',
            'aliquota_ibs': str(regra.aliquota_ibs) if regra else '0',
            'aliquota_cbs': str(regra.aliquota_cbs) if regra else '0',
        })
    return {'itens': itens, 'total': str(venda.total)}


def _nova_ref(loja, tipo: str, venda_id=None) -> str:
    suffix = uuid.uuid4().hex[:10]
    base = f'{loja.id}-{tipo}-{venda_id or 0}-{suffix}'
    return base[:64]


def _atualizar_data_emissao_payload(payload: dict) -> dict:
    p = copy.deepcopy(payload)
    tz = timezone.get_current_timezone()
    p['data_emissao'] = timezone.localtime(timezone.now(), tz).isoformat(timespec='seconds')
    p.pop('serie', None)
    p.pop('numero', None)
    return p


def _nfe_dados_from_payload(payload: dict, produto) -> dict:
    item = (payload.get('items') or [{}])[0]
    fp = (payload.get('formas_pagamento') or [{}])[0]
    qtd = float(item.get('quantidade_comercial') or item.get('quantidade') or 1)
    v_unit = float(item.get('valor_unitario_comercial') or item.get('valor_unitario') or 0)
    if v_unit <= 0 and qtd > 0:
        bruto = float(item.get('valor_bruto') or 0)
        if bruto > 0:
            v_unit = round(bruto / qtd, 2)
    from .nfe_catalog import cfop_exige_grupo_combustivel

    cfop = ''.join(c for c in str(item.get('cfop') or '') if c.isdigit())[:4]
    vols = payload.get('volumes') or []
    v0 = vols[0] if vols else {}
    peso_l = float(v0.get('peso_liquido') or 0)
    if peso_l <= 0:
        peso_l = float(item.get('icms_base_calculo_mono_retido') or 0)
    peso_b = float(v0.get('peso_bruto') or 0)
    q_vol = int(v0.get('quantidade') or 0)
    trib = payload.get('tributacao_nfe') or payload.get('tributacao') or 'produto'
    if cfop_exige_grupo_combustivel(cfop) and trib in ('produto', 'csosn_102', ''):
        trib = 'cst_61_combustivel'
    return {
        'produto': produto,
        'quantidade': qtd,
        'preco_unitario': v_unit,
        'natureza_operacao': payload.get('natureza_operacao') or 'VENDA',
        'cfop': cfop or item.get('cfop'),
        'finalidade_emissao': payload.get('finalidade_emissao') or '1',
        'forma_pagamento': fp.get('forma_pagamento') or '99',
        'valor_desconto': float(payload.get('valor_desconto') or 0),
        'valor_acrescimo': float(payload.get('valor_outras_despesas') or 0),
        'cpf_destinatario': payload.get('cpf_destinatario') or '',
        'cnpj_destinatario': payload.get('cnpj_destinatario') or '',
        'nome_destinatario': payload.get('nome_destinatario') or '',
        'logradouro': payload.get('logradouro_destinatario') or '',
        'numero': payload.get('numero_destinatario') or '',
        'bairro': payload.get('bairro_destinatario') or '',
        'municipio': payload.get('municipio_destinatario') or '',
        'uf': payload.get('uf_destinatario') or '',
        'cep': payload.get('cep_destinatario') or '',
        'codigo_municipio': payload.get('codigo_municipio_destinatario') or '',
        'complemento': payload.get('complemento_destinatario') or '',
        'indicador_ie_destinatario': payload.get('indicador_inscricao_estadual_destinatario') or '9',
        'inscricao_estadual_destinatario': payload.get('inscricao_estadual_destinatario') or '',
        'presenca_comprador': payload.get('presenca_comprador') or '1',
        'modalidade_frete': payload.get('modalidade_frete') or '9',
        'valor_frete': float(payload.get('valor_frete') or 0),
        'peso_liquido': peso_l,
        'peso_bruto': peso_b,
        'quantidade_volumes': q_vol,
        'consumidor_final': payload.get('consumidor_final'),
        'tributacao': trib,
    }


def _resolver_produto_documento_nfe(loja, doc: DocumentoFiscal, payload: dict):
    from app_pdv.models import Produto
    from .produto_fiscal import resolver_produto_do_item_payload

    if doc.produto_avulso_id:
        return doc.produto_avulso
    snap = doc.snapshot_tributario or {}
    pid = snap.get('produto_id')
    if pid:
        try:
            prod = Produto.objects.filter(pk=int(pid), loja=loja).first()
            if prod:
                return prod
        except (TypeError, ValueError):
            pass
    items = payload.get('items') or []
    if items:
        return resolver_produto_do_item_payload(loja, items[0])
    return None


def _montar_payload_para_reemissao(cfg: FiscalConfig, loja, doc: DocumentoFiscal) -> dict:
    from .focus_payload import (
        montar_payload_emissao,
        montar_payload_nfe_form,
        montar_payload_nfce_avulso,
        reenriquecer_payload_nfe_reemissao,
    )

    snap = doc.snapshot_tributario or {}
    payload_orig = doc.payload_envio if isinstance(doc.payload_envio, dict) else {}

    if doc.tipo == 'nfe' and payload_orig.get('items'):
        produto = _resolver_produto_documento_nfe(loja, doc, payload_orig)
        if produto:
            try:
                return montar_payload_nfe_form(
                    cfg, loja, _nfe_dados_from_payload(payload_orig, produto),
                )
            except ValueError as exc:
                raise FocusNFeError(str(exc)) from exc
        try:
            return reenriquecer_payload_nfe_reemissao(loja, payload_orig)
        except ValueError as exc:
            raise FocusNFeError(str(exc)) from exc

    if snap.get('emissao_nfe_form') and doc.produto_avulso_id:
        try:
            return montar_payload_nfe_form(
                cfg, loja, _nfe_dados_from_payload(payload_orig, doc.produto_avulso),
            )
        except ValueError as exc:
            raise FocusNFeError(str(exc)) from exc

    if payload_orig.get('items'):
        if doc.tipo == 'nfe':
            try:
                return reenriquecer_payload_nfe_reemissao(loja, payload_orig)
            except ValueError as exc:
                raise FocusNFeError(str(exc)) from exc
        return _atualizar_data_emissao_payload(payload_orig)

    if doc.venda_id:
        return montar_payload_emissao(cfg, loja, tipo=doc.tipo, venda=doc.venda)

    if snap.get('emissao_avulsa') and doc.produto_avulso_id:
        fp = (payload_orig.get('formas_pagamento') or [{}])[0]
        try:
            from app_pdv.models import Produto

            itens_recon = []
            for linha in snap.get('itens') or []:
                prod = Produto.objects.filter(pk=int(linha.get('produto_id') or 0), loja=loja).first()
                if not prod:
                    continue
                itens_recon.append({
                    'produto': prod,
                    'quantidade': float(linha.get('quantidade') or 1),
                    'preco_unitario': float(linha.get('preco_unitario') or 0),
                    'valor_desconto': float(linha.get('valor_desconto') or 0),
                    'valor_acrescimo': float(linha.get('valor_acrescimo') or 0),
                })
            return montar_payload_nfce_avulso(
                cfg, loja, doc.produto_avulso,
                quantidade=float(snap.get('quantidade') or 1),
                preco_unitario=float(snap.get('preco_unitario') or 0),
                forma_pagamento=fp.get('forma_pagamento') or '99',
                interestadual=payload_orig.get('local_destino') == '2',
                valor_desconto=float(payload_orig.get('valor_desconto') or 0),
                valor_acrescimo=float(payload_orig.get('valor_outras_despesas') or 0),
                cpf_destinatario=payload_orig.get('cpf_destinatario') or '',
                cnpj_destinatario=payload_orig.get('cnpj_destinatario') or '',
                nome_destinatario=payload_orig.get('nome_destinatario') or '',
                itens=itens_recon or None,
                pagamentos=payload_orig.get('formas_pagamento') or snap.get('pagamentos') or None,
            )
        except ValueError as exc:
            raise FocusNFeError(str(exc)) from exc

    raise FocusNFeError('Não há dados suficientes para reemitir este documento.')


def _provedor_acbr(cfg: FiscalConfig):
    from .acbr_client import client_from_fiscal_config

    client = client_from_fiscal_config(cfg)
    return client if client.credenciais_ok() else None


def _mensagem_acbr_api_amigavel(exc, cfg: FiscalConfig) -> str:
    """Traduz rejeição JWT/audience para orientação prática (Lib vs API)."""
    raw = str(exc or '')
    baixo = raw.lower()
    if 'audience' in baixo or 'invalid claims' in baixo or 'aud' in baixo and 'claim' in baixo:
        amb = (getattr(cfg, 'ambiente', '') or '').strip() or '—'
        return (
            'ACBr API rejeitou o token OAuth (Audience/JWT inválido). '
            f'A loja está em ambiente "{amb}" com provedor ACBr API, mas as credenciais '
            'do servidor emitem token de outro ambiente (ex.: produção vs homologação) '
            'ou a conta API está sem crédito/inativa. '
            'Corrija em Integração API: use ACBrLib Pro (certificado A1) — padrão recomendado. '
            f'Detalhe técnico: {raw[:220]}'
        )
    return raw


def _mensagem_sefaz_amigavel(status_sefaz: str, mensagem: str) -> str:
    """Complementa rejeições frequentes com orientação de cadastro."""
    raw = (mensagem or '').strip()
    codigo = str(status_sefaz or '').strip()
    baixo = raw.lower()
    if codigo == '462' or 'codigo identificador do csc' in baixo or 'idcsc' in baixo.replace(' ', ''):
        return (
            f'{raw} '
            'O CSC ID/Token desta loja não está cadastrado na SEFAZ para este CNPJ/ambiente. '
            'Em Config. Fiscal, informe o CSC emitido no portal da SEFAZ para o CNPJ da loja '
            '(homologação e produção têm CSC diferentes). Não use CSC de outra empresa.'
        )[:500]
    return raw[:500] if raw else raw


def _reservar_proximo_numero(cfg: FiscalConfig, tipo: str) -> tuple[FiscalConfig, int, int]:
    """Consome o próximo número ANTES do envio à SEFAZ.

    Evita SEFAZ 539 no lote: se a 1ª tentativa autorizar e a conexão cair, o rollback
    não pode devolver o mesmo número para a venda seguinte.
    """
    campo_numero = 'proximo_numero_nfe' if tipo == 'nfe' else 'proximo_numero_nfce'
    campo_serie = 'serie_nfe' if tipo == 'nfe' else 'serie_nfce'
    cfg = FiscalConfig.objects.select_for_update().get(pk=cfg.pk)
    numero = int(getattr(cfg, campo_numero) or 1)
    serie = int(getattr(cfg, campo_serie) or 1)
    setattr(cfg, campo_numero, numero + 1)
    cfg.save(update_fields=[campo_numero])
    return cfg, numero, serie


def _eh_duplicidade_chave_diferente(retorno: dict | None) -> bool:
    if not isinstance(retorno, dict):
        return False
    if str(retorno.get('status_sefaz') or '').strip() == '539':
        return True
    msg = str(retorno.get('mensagem_sefaz') or retorno.get('mensagem') or '').lower()
    return '539' in msg and 'duplicidade' in msg


def _disparar_emissao_acbr(doc: DocumentoFiscal, cfg: FiscalConfig, payload: dict):
    import time

    from .acbr_client import AcbrApiError
    from .acbr_payload import pedido_emissao, retorno_acbr_para_interno

    tipo = _endpoint_tipo(doc.tipo)
    max_tentativas = 4
    dfe = None
    numero = serie = None
    for tentativa in range(1, max_tentativas + 1):
        cfg, numero, serie = _reservar_proximo_numero(cfg, tipo)
        try:
            pedido = pedido_emissao(cfg, payload, tipo=tipo, ref=doc.ref, numero=numero, serie=serie)
        except ValueError as exc:
            raise FocusNFeError(str(exc)) from exc
        DocumentoFiscalEvento.objects.create(
            documento=doc,
            tipo='envio',
            descricao=f'Documento enviado para ACBr API ({pedido["ambiente"]}) nNF={numero} tentativa={tentativa}',
            payload=pedido,
        )
        client = _provedor_acbr(cfg)
        try:
            dfe = client.emitir_dfe(tipo, pedido)
            for _ in range(3):
                if not isinstance(dfe, dict) or (dfe.get('status') or '') != 'pendente' or not dfe.get('id'):
                    break
                time.sleep(2)
                dfe = client.consultar_dfe(tipo, dfe['id'])
        except AcbrApiError as exc:
            doc.status = 'erro'
            doc.numero = str(numero)
            doc.serie = str(serie)
            doc.mensagem_sefaz = _mensagem_acbr_api_amigavel(exc, cfg)[:500]
            doc.payload_retorno = exc.payload if isinstance(exc.payload, dict) else {'raw': exc.payload}
            doc.save(update_fields=['status', 'numero', 'serie', 'mensagem_sefaz', 'payload_retorno', 'atualizado_em'])
            DocumentoFiscalEvento.objects.create(
                documento=doc, tipo='erro', descricao=str(exc)[:500], payload=doc.payload_retorno,
            )
            raise FocusNFeError(str(exc), status_code=exc.status_code, payload=exc.payload) from exc
        interno = retorno_acbr_para_interno(dfe if isinstance(dfe, dict) else {})
        if _eh_duplicidade_chave_diferente(interno) and tentativa < max_tentativas:
            DocumentoFiscalEvento.objects.create(
                documento=doc,
                tipo='retry_numero',
                descricao=f'SEFAZ 539 em nNF={numero}; reservando próximo número (tentativa {tentativa}/{max_tentativas})',
                payload=interno if isinstance(interno, dict) else {},
            )
            continue
        _aplicar_retorno_focus(doc, interno)
        return doc
    _aplicar_retorno_focus(doc, retorno_acbr_para_interno(dfe if isinstance(dfe, dict) else {}))
    return doc


def _sincronizar_csc_acbr_api(cfg: FiscalConfig) -> FiscalConfig:
    """Alinha CSC e telefone com a ACBr API (CSC evita 464; fone aparece no DANFE)."""
    from .acbr_client import AcbrApiError, client_from_fiscal_config

    if not ((getattr(cfg, 'acbr_client_id', '') or '').strip() and (getattr(cfg, 'acbr_client_secret', '') or '').strip()):
        return cfg
    cnpj = ''.join(ch for ch in str(getattr(cfg, 'cnpj', '') or '') if ch.isdigit())
    if len(cnpj) not in (11, 14):
        return cfg
    client = client_from_fiscal_config(cfg)
    updates: list[str] = []
    try:
        data = client.consultar_config_nfce(cnpj)
    except AcbrApiError as exc:
        logger.warning('Não foi possível sincronizar CSC da ACBr API: %s', exc)
        data = None
    sefaz = (data or {}).get('sefaz') if isinstance(data, dict) else None
    if isinstance(sefaz, dict):
        api_id = str(sefaz.get('id_csc') or '').strip()
        api_csc = str(sefaz.get('csc') or '').strip()
        if api_id and api_csc:
            id6 = api_id.zfill(6) if api_id.isdigit() else api_id
            if (cfg.csc_id or '').strip() != id6 or (cfg.csc_token or '').strip() != api_csc:
                cfg.csc_id = id6
                cfg.csc_token = api_csc
                updates.extend(['csc_id', 'csc_token'])
                logger.info('CSC sincronizado da ACBr API para loja/config %s (IdCSC=%s)', cfg.pk, id6)
    if not (cfg.telefone or '').strip():
        try:
            emp = client._request('GET', f'empresas/{cnpj}')
            fone = ''.join(ch for ch in str((emp or {}).get('fone') or '') if ch.isdigit())
            if fone:
                cfg.telefone = fone
                updates.append('telefone')
                logger.info('Telefone emitente sincronizado da ACBr API (%s)', fone)
        except AcbrApiError as exc:
            logger.warning('Não foi possível obter telefone da empresa na ACBr API: %s', exc)
    if updates:
        cfg.save(update_fields=updates)
    return cfg


def _disparar_emissao_acbr_lib(doc: DocumentoFiscal, cfg: FiscalConfig, payload: dict):
    from .acbr_lib_client import (
        AcbrLibError,
        AcbrLibClient,
        config_worker_from_fiscal,
        salvar_arquivos_lib,
    )
    from .acbr_lib_ini import montar_ini_nfe
    from .acbr_lib_retorno import retorno_lib_para_interno

    tipo = _endpoint_tipo(doc.tipo)
    cfg = FiscalConfig.objects.select_for_update().get(pk=cfg.pk)
    if tipo == 'nfce':
        cfg = _sincronizar_csc_acbr_api(cfg)
    if not payload.get('fone_emitente'):
        fone = ''.join(ch for ch in str(getattr(cfg, 'telefone', '') or '') if ch.isdigit())
        if fone:
            payload = {**payload, 'fone_emitente': fone}

    worker_cfg = config_worker_from_fiscal(cfg)
    worker_cfg['modelo'] = '55' if tipo == 'nfe' else '65'
    if tipo == 'nfce' and not (cfg.csc_id and cfg.csc_token):
        raise FocusNFeError('CSC ID e CSC Token são obrigatórios para NFC-e via ACBrLib.')
    if not (worker_cfg.get('pfx_path') or '').strip():
        raise FocusNFeError('Envie o certificado A1 (.pfx) em Integração API (modo ACBrLib).')

    client = AcbrLibClient()
    max_tentativas = 4
    bruto = None
    interno = {}
    numero = serie = None
    for tentativa in range(1, max_tentativas + 1):
        cfg, numero, serie = _reservar_proximo_numero(cfg, tipo)
        try:
            ini = montar_ini_nfe(cfg, payload, tipo=tipo, numero=numero, serie=serie)
        except ValueError as exc:
            raise FocusNFeError(str(exc)) from exc

        DocumentoFiscalEvento.objects.create(
            documento=doc,
            tipo='envio',
            descricao=f'Documento enviado para ACBrLib ({cfg.ambiente}) nNF={numero} tentativa={tentativa}',
            payload={'ini_preview': ini[:2000], 'config': {**worker_cfg, 'pfx_senha': '***'}},
        )
        try:
            bruto = client.emitir(worker_cfg, ini)
        except AcbrLibError as exc:
            # Número já consumido: se a SEFAZ autorizou e a conexão caiu, a próxima
            # emissão do lote não reutiliza o mesmo nNF (evita 539).
            doc.status = 'erro'
            doc.numero = str(numero)
            doc.serie = str(serie)
            doc.mensagem_sefaz = str(exc)[:500]
            doc.payload_retorno = exc.payload if isinstance(exc.payload, dict) else {'raw': exc.payload}
            doc.save(update_fields=['status', 'numero', 'serie', 'mensagem_sefaz', 'payload_retorno', 'atualizado_em'])
            DocumentoFiscalEvento.objects.create(
                documento=doc, tipo='erro', descricao=str(exc)[:500], payload=doc.payload_retorno,
            )
            raise FocusNFeError(str(exc), status_code=exc.status_code, payload=exc.payload) from exc

        interno = retorno_lib_para_interno(bruto if isinstance(bruto, dict) else {}, numero=numero, serie=serie)
        if _eh_duplicidade_chave_diferente(interno) and tentativa < max_tentativas:
            DocumentoFiscalEvento.objects.create(
                documento=doc,
                tipo='retry_numero',
                descricao=f'SEFAZ 539 em nNF={numero}; reservando próximo número (tentativa {tentativa}/{max_tentativas})',
                payload=interno if isinstance(interno, dict) else {},
            )
            continue

        chave = interno.get('chave_nfe') or interno.get('chave') or ''
        arquivos = salvar_arquivos_lib(
            doc.loja_id, chave or doc.ref,
            xml_b64=(bruto or {}).get('xml_b64') or '',
            pdf_b64=(bruto or {}).get('pdf_b64') or '',
        )
        interno.update(arquivos)
        if arquivos.get('caminho_xml'):
            interno['caminho_xml_nota_fiscal'] = arquivos['caminho_xml']
        if arquivos.get('caminho_pdf'):
            interno['caminho_danfe'] = arquivos['caminho_pdf']
        _aplicar_retorno_focus(doc, interno)
        return doc

    _aplicar_retorno_focus(doc, interno)
    return doc


def _disparar_emissao_focus(
    doc: DocumentoFiscal,
    cfg: FiscalConfig,
    payload: dict,
    *,
    params_extra: dict | None = None,
) -> DocumentoFiscal:
    endpoint = _endpoint_tipo(doc.tipo)
    # NF-e/NFC-e: somente ACBrLib (padrão) ou ACBr API — Focus removido.
    if endpoint in ('nfce', 'nfe'):
        if (getattr(cfg, 'provedor_emissao', 'lib') or 'lib') == 'lib':
            return _disparar_emissao_acbr_lib(doc, cfg, payload)
        if _provedor_acbr(cfg):
            return _disparar_emissao_acbr(doc, cfg, payload)
        raise FocusNFeError(
            'Configure a ACBrLib Pro (certificado A1) em Integração API. '
            'A emissão Focus NFe foi descontinuada neste sistema.',
        )
    # NFS-e ainda pode usar Focus se token existir (legado); caso contrário ACBr API.
    if _provedor_acbr(cfg):
        return _disparar_emissao_acbr(doc, cfg, payload)
    if not cfg.focus_token:
        raise FocusNFeError('Configure as credenciais fiscais em Integração API.')
    DocumentoFiscalEvento.objects.create(
        documento=doc,
        tipo='envio',
        descricao='Documento enviado para Focus NFe (NFS-e legado)',
        payload=payload,
    )
    client = client_from_config(cfg)
    try:
        retorno = client.emitir_nfse(doc.ref, payload, query_params=params_extra or None)
    except FocusNFeError as exc:
        doc.status = 'erro'
        doc.mensagem_sefaz = str(exc)
        doc.payload_retorno = exc.payload
        doc.save(update_fields=['status', 'mensagem_sefaz', 'payload_retorno', 'atualizado_em'])
        DocumentoFiscalEvento.objects.create(
            documento=doc, tipo='erro', descricao=str(exc), payload=exc.payload,
        )
        raise

    _aplicar_retorno_focus(doc, retorno)
    return doc


def _endpoint_tipo(tipo: str) -> str:
    return {
        'nfe': 'nfe',
        'nfce': 'nfce',
        'nfse': 'nfse',
        'nfse_nacional': 'nfse',
    }.get(tipo, 'nfce')


def _provedor_lib_ok(cfg: FiscalConfig) -> bool:
    from .acbr_lib_client import acbr_lib_habilitada

    if (getattr(cfg, 'provedor_emissao', 'lib') or 'lib') != 'lib':
        return False
    if not acbr_lib_habilitada():
        return False
    return bool((getattr(cfg, 'acbr_lib_pfx_path', '') or '').strip())


@transaction.atomic
def emitir_documento(loja, usuario, *, tipo='nfce', venda=None, avulso=None, nfe_dados=None, payload_extra=None):
    cfg = get_or_create_config(loja)
    usa_lib = (getattr(cfg, 'provedor_emissao', 'lib') or 'lib') == 'lib'
    if tipo in ('nfce', 'nfe'):
        if usa_lib:
            from .acbr_lib_client import acbr_lib_habilitada
            if not acbr_lib_habilitada():
                raise FocusNFeError('ACBrLib desabilitada no servidor (ACBR_LIB_ENABLED).')
            if not (cfg.acbr_lib_pfx_path or '').strip():
                raise FocusNFeError('Envie o certificado A1 (.pfx) em Integração API para emitir via ACBrLib.')
        elif not _provedor_acbr(cfg):
            raise FocusNFeError('Configure o Client ID e o Client Secret da ACBr API em Integração API.')
    if tipo.startswith('nfse') and not cfg.focus_token and not _provedor_acbr(cfg):
        raise FocusNFeError('Configure as credenciais da ACBr API em Integração API.')

    if tipo == 'nfe' and not cfg.emite_nfe:
        raise FocusNFeError('Emissão de NF-e desabilitada nesta loja.')
    if tipo == 'nfce' and not cfg.emite_nfce:
        raise FocusNFeError('Emissão de NFC-e desabilitada nesta loja.')
    if tipo.startswith('nfse') and not (cfg.emite_nfse or cfg.emite_nfse_nacional):
        raise FocusNFeError('Emissão de NFS-e desabilitada nesta loja.')

    produto_avulso = None
    if nfe_dados:
        itens_nfe = nfe_dados.get('itens') or []
        produto_avulso = nfe_dados.get('produto') or (itens_nfe[0]['produto'] if itens_nfe else None)
        if itens_nfe:
            bruto = 0.0
            desconto = 0.0
            acrescimo = 0.0
            for linha in itens_nfe:
                bruto += float(linha['quantidade']) * float(linha['preco_unitario'])
                desconto += float(linha.get('valor_desconto') or 0)
                acrescimo += float(linha.get('valor_acrescimo') or 0)
        else:
            bruto = float(nfe_dados['quantidade']) * float(nfe_dados['preco_unitario'])
            desconto = float(nfe_dados.get('valor_desconto') or 0)
            acrescimo = float(nfe_dados.get('valor_acrescimo') or 0)
        valor = Decimal(str(round(max(bruto - desconto + acrescimo, 0.01), 2)))
        ref = _nova_ref(loja, 'nfe', f'nfe{produto_avulso.id if produto_avulso else "x"}')
        snapshot = {
            'emissao_nfe_form': True,
            'produto_id': getattr(produto_avulso, 'id', None),
            'itens': [
                {
                    'produto_id': linha['produto'].id,
                    'quantidade': str(linha['quantidade']),
                    'preco_unitario': str(linha['preco_unitario']),
                    'valor_desconto': str(linha.get('valor_desconto') or 0),
                    'valor_acrescimo': str(linha.get('valor_acrescimo') or 0),
                }
                for linha in itens_nfe
            ],
            'pagamentos': nfe_dados.get('pagamentos') or [],
        }
        tipo = 'nfe'
    elif avulso:
        itens_av = avulso.get('itens') or []
        produto_avulso = avulso.get('produto') or (itens_av[0]['produto'] if itens_av else None)
        if not produto_avulso:
            raise FocusNFeError('Informe ao menos um produto para a emissão avulsa.')
        if produto_avulso.loja_id != loja.id:
            raise FocusNFeError('Produto não pertence à loja atual.')
        if itens_av:
            bruto = 0.0
            desconto = 0.0
            acrescimo = 0.0
            for linha in itens_av:
                bruto += float(linha['quantidade']) * float(linha['preco_unitario'])
                desconto += float(linha.get('valor_desconto') or 0)
                acrescimo += float(linha.get('valor_acrescimo') or 0)
        else:
            bruto = float(avulso['quantidade']) * float(avulso['preco_unitario'])
            desconto = float(avulso.get('valor_desconto') or 0)
            acrescimo = float(avulso.get('valor_acrescimo') or 0)
        valor = Decimal(str(round(max(bruto - desconto + acrescimo, 0.01), 2)))
        ref = _nova_ref(loja, tipo, f'av{produto_avulso.id}')
        snapshot = {
            'emissao_avulsa': True,
            'produto_id': produto_avulso.id,
            'quantidade': str(avulso.get('quantidade') or (itens_av[0]['quantidade'] if itens_av else 1)),
            'preco_unitario': str(avulso.get('preco_unitario') or (itens_av[0]['preco_unitario'] if itens_av else 0)),
            'itens': [
                {
                    'produto_id': linha['produto'].id,
                    'quantidade': str(linha['quantidade']),
                    'preco_unitario': str(linha['preco_unitario']),
                    'valor_desconto': str(linha.get('valor_desconto') or 0),
                    'valor_acrescimo': str(linha.get('valor_acrescimo') or 0),
                }
                for linha in itens_av
            ],
            'pagamentos': avulso.get('pagamentos') or [],
        }
    elif venda:
        snapshot = montar_snapshot_itens(loja, venda)
        valor = Decimal(str(venda.total))
        ref = _nova_ref(loja, tipo, getattr(venda, 'id', None))
    else:
        raise FocusNFeError('Informe a venda, emissão avulsa ou dados NF-e.')

    try:
        if nfe_dados:
            from .focus_payload import montar_payload_nfe_form
            payload = montar_payload_nfe_form(cfg, loja, nfe_dados)
        else:
            payload = montar_payload_emissao(
                cfg, loja, tipo=tipo, venda=venda, avulso=avulso if avulso else None,
            )
    except ValueError as exc:
        raise FocusNFeError(str(exc)) from exc
    params_extra = {}
    if cfg.contingencia_ativa and tipo == 'nfce':
        params_extra['forma_emissao'] = 'offline'
    if payload_extra:
        payload.update(payload_extra)

    serie_map = {
        'nfe': cfg.serie_nfe,
        'nfce': cfg.serie_nfce,
        'nfse': cfg.serie_nfse,
        'nfse_nacional': cfg.serie_nfse,
    }
    doc = DocumentoFiscal.objects.create(
        loja=loja,
        venda=venda,
        produto_avulso=produto_avulso,
        tipo=tipo,
        ref=ref,
        status='processando',
        valor_total=valor,
        serie=str(serie_map.get(tipo, 1)),
        payload_envio=payload,
        snapshot_tributario=snapshot,
        em_contingencia=cfg.contingencia_ativa,
        criado_por=usuario if getattr(usuario, 'is_authenticated', False) else None,
    )
    try:
        return _disparar_emissao_focus(doc, cfg, payload, params_extra=params_extra or None)
    except FocusNFeError as exc:
        # Mantém o documento e o número já reservado (não faz rollback do nNF).
        # No lote, a próxima venda usa o próximo número e evita SEFAZ 539.
        if doc.status == 'processando':
            doc.status = 'erro'
            doc.mensagem_sefaz = str(exc)[:500]
            doc.save(update_fields=['status', 'mensagem_sefaz', 'atualizado_em'])
        return doc


@transaction.atomic
def reemitir_documento(loja, usuario, documento_origem: DocumentoFiscal) -> DocumentoFiscal:
    """Nova referência + mesmo conteúdo (payload salvo ou reconstruído)."""
    doc_orig = documento_origem
    if doc_orig.loja_id != loja.id:
        raise FocusNFeError('Documento não pertence à loja atual.')
    if doc_orig.status not in ('erro', 'denegado'):
        raise FocusNFeError('Só documentos com erro ou denegados podem ser reemitidos.')

    cfg = get_or_create_config(loja)
    tipo = doc_orig.tipo
    if tipo == 'nfe' and not cfg.emite_nfe:
        raise FocusNFeError('Emissão de NF-e desabilitada nesta loja.')
    if tipo == 'nfce' and not cfg.emite_nfce:
        raise FocusNFeError('Emissão de NFC-e desabilitada nesta loja.')
    if tipo.startswith('nfse') and not (cfg.emite_nfse or cfg.emite_nfse_nacional):
        raise FocusNFeError('Emissão de NFS-e desabilitada nesta loja.')

    payload = _montar_payload_para_reemissao(cfg, loja, doc_orig)
    ref_id = doc_orig.venda_id or doc_orig.produto_avulso_id or doc_orig.id
    ref = _nova_ref(loja, tipo, ref_id)

    serie_map = {
        'nfe': cfg.serie_nfe,
        'nfce': cfg.serie_nfce,
        'nfse': cfg.serie_nfse,
        'nfse_nacional': cfg.serie_nfse,
    }
    doc = DocumentoFiscal.objects.create(
        loja=loja,
        venda=doc_orig.venda,
        produto_avulso=doc_orig.produto_avulso,
        tipo=tipo,
        ref=ref,
        status='processando',
        valor_total=doc_orig.valor_total,
        serie=str(serie_map.get(tipo, 1)),
        payload_envio=payload,
        snapshot_tributario=doc_orig.snapshot_tributario or {},
        em_contingencia=cfg.contingencia_ativa,
        criado_por=usuario if getattr(usuario, 'is_authenticated', False) else None,
    )
    DocumentoFiscalEvento.objects.create(
        documento=doc,
        tipo='reemissao',
        descricao=f'Reemissão do documento #{doc_orig.id} (ref {doc_orig.ref})',
        payload={'documento_origem_id': doc_orig.id, 'ref_origem': doc_orig.ref},
    )
    params_extra = {}
    if cfg.contingencia_ativa and tipo == 'nfce':
        params_extra['forma_emissao'] = 'offline'
    try:
        return _disparar_emissao_focus(doc, cfg, payload, params_extra=params_extra or None)
    except FocusNFeError:
        return doc


def _aplicar_retorno_focus(doc: DocumentoFiscal, retorno: dict):
    if not isinstance(retorno, dict):
        retorno = {'raw': retorno}
    doc.payload_retorno = retorno
    status = (retorno.get('status') or '').lower()
    mapping = {
        'autorizado': 'autorizado',
        'autorizada': 'autorizado',
        'processando_autorizacao': 'processando',
        'erro_autorizacao': 'erro',
        'erro': 'erro',
        'cancelado': 'cancelado',
        'denegado': 'denegado',
    }
    if status in mapping:
        doc.status = mapping[status]
    sefaz = str(retorno.get('status_sefaz') or doc.status_sefaz or '').strip()
    if sefaz in ('100', '150') and doc.status not in ('cancelado', 'denegado'):
        doc.status = 'autorizado'
    doc.numero = str(retorno.get('numero') or doc.numero or '')
    doc.serie = str(retorno.get('serie') or doc.serie or '')
    doc.chave_acesso = str(retorno.get('chave_nfe') or retorno.get('chave') or doc.chave_acesso or '')
    doc.protocolo = str(retorno.get('protocolo') or doc.protocolo or '')
    doc.status_sefaz = str(retorno.get('status_sefaz') or '')
    msg_bruta = str(retorno.get('mensagem_sefaz') or retorno.get('mensagem') or '')
    doc.mensagem_sefaz = _mensagem_sefaz_amigavel(doc.status_sefaz, msg_bruta)
    from .focus_arquivos import resolver_url_arquivo_focus

    cfg = get_or_create_config(doc.loja)
    caminho_xml = retorno.get('caminho_xml_nota_fiscal') or retorno.get('caminho_xml') or ''
    caminho_pdf = retorno.get('caminho_danfe') or retorno.get('caminho_pdf') or ''
    doc.caminho_xml = str(caminho_xml)
    doc.caminho_pdf = str(caminho_pdf)
    doc.url_xml = resolver_url_arquivo_focus(cfg, str(caminho_xml))
    doc.url_pdf = resolver_url_arquivo_focus(cfg, str(caminho_pdf))
    doc.save()
    from .focus_arquivos import preencher_caminhos_acbr
    preencher_caminhos_acbr(doc)
    DocumentoFiscalEvento.objects.create(
        documento=doc, tipo='retorno_focus', descricao=f'Status: {doc.status}', payload=retorno,
    )


def _cnpj_emitente_cfg(cfg: FiscalConfig) -> str:
    return ''.join(c for c in str(getattr(cfg, 'cnpj', '') or '') if c.isdigit())


def _cancelar_documento_acbr_lib(doc: DocumentoFiscal, cfg: FiscalConfig, justificativa: str):
    from .acbr_lib_client import AcbrLibClient, AcbrLibError, acbr_lib_habilitada, config_worker_from_fiscal
    from .acbr_lib_retorno import retorno_cancelamento_lib

    if not acbr_lib_habilitada():
        raise FocusNFeError('ACBrLib desabilitada no servidor (ACBR_LIB_ENABLED).')
    if not (cfg.acbr_lib_pfx_path or '').strip():
        raise FocusNFeError('Envie o certificado A1 (.pfx) em Integração API para cancelar via ACBrLib.')
    if doc.status != 'autorizado':
        raise FocusNFeError('Só documentos autorizados podem ser cancelados na SEFAZ.')
    chave = ''.join(c for c in str(doc.chave_acesso or '') if c.isdigit())
    if len(chave) != 44:
        raise FocusNFeError('Documento sem chave de acesso válida para cancelamento.')
    cnpj = _cnpj_emitente_cfg(cfg)
    if len(cnpj) not in (11, 14):
        raise FocusNFeError('CNPJ do emitente não configurado na Integração fiscal.')

    worker_cfg = config_worker_from_fiscal(cfg)
    worker_cfg['modelo'] = chave[20:22] if chave[20:22] in ('55', '65') else ('55' if doc.tipo == 'nfe' else '65')
    try:
        bruto = AcbrLibClient().cancelar(
            worker_cfg,
            chave=chave,
            justificativa=justificativa,
            cnpj=cnpj,
            lote=max(1, int(doc.id or 1)),
        )
    except AcbrLibError as exc:
        raise FocusNFeError(str(exc), status_code=exc.status_code, payload=exc.payload) from exc

    interno = retorno_cancelamento_lib(bruto if isinstance(bruto, dict) else {})
    if not interno.get('ok'):
        raise FocusNFeError(
            interno.get('mensagem_sefaz') or 'SEFAZ rejeitou o cancelamento.',
            payload=interno,
        )
    doc.status = 'cancelado'
    doc.cancelado_em = timezone.now()
    doc.motivo_cancelamento = justificativa
    if interno.get('status_sefaz'):
        doc.status_sefaz = str(interno['status_sefaz'])
    if interno.get('mensagem_sefaz'):
        doc.mensagem_sefaz = str(interno['mensagem_sefaz'])
    if interno.get('protocolo'):
        doc.protocolo = str(interno['protocolo'])
    doc.payload_retorno = interno
    doc.save()
    DocumentoFiscalEvento.objects.create(
        documento=doc, tipo='cancelamento', descricao=justificativa, payload=interno,
    )
    return doc


def cancelar_documento(doc: DocumentoFiscal, justificativa: str):
    """Cancela NF-e/NFC-e via ACBrLib Pro (SEFAZ). Sem Focus."""
    cfg = get_or_create_config(doc.loja)
    if _endpoint_tipo(doc.tipo) not in ('nfe', 'nfce'):
        raise FocusNFeError('Cancelamento via ACBrLib disponível apenas para NF-e e NFC-e.')
    # Integração Focus removida: sempre ACBrLib para documentos eletrônicos.
    return _cancelar_documento_acbr_lib(doc, cfg, justificativa)


def _carta_correcao_acbr_lib(doc: DocumentoFiscal, cfg: FiscalConfig, texto: str):
    from .acbr_lib_client import AcbrLibClient, AcbrLibError, acbr_lib_habilitada, config_worker_from_fiscal
    from .acbr_lib_retorno import retorno_carta_correcao_lib

    if not acbr_lib_habilitada():
        raise FocusNFeError('ACBrLib desabilitada no servidor (ACBR_LIB_ENABLED).')
    if not (cfg.acbr_lib_pfx_path or '').strip():
        raise FocusNFeError('Envie o certificado A1 (.pfx) em Integração API para enviar CC-e via ACBrLib.')
    if doc.status != 'autorizado':
        raise FocusNFeError('Só NF-e autorizadas aceitam carta de correção.')
    chave = ''.join(c for c in str(doc.chave_acesso or '') if c.isdigit())
    if len(chave) != 44:
        raise FocusNFeError('Documento sem chave de acesso válida para CC-e.')
    cnpj = _cnpj_emitente_cfg(cfg)
    if len(cnpj) not in (11, 14):
        raise FocusNFeError('CNPJ do emitente não configurado na Integração fiscal.')

    # Sequência: 1 + quantidade de CC-e já registradas nos eventos.
    n_seq = 1 + DocumentoFiscalEvento.objects.filter(documento=doc, tipo='carta_correcao').count()
    worker_cfg = config_worker_from_fiscal(cfg)
    worker_cfg['modelo'] = '55'
    try:
        bruto = AcbrLibClient().carta_correcao(
            worker_cfg,
            chave=chave,
            correcao=texto,
            cnpj=cnpj,
            n_seq_evento=n_seq,
            lote=max(1, int(doc.id or 1)),
        )
    except AcbrLibError as exc:
        raise FocusNFeError(str(exc), status_code=exc.status_code, payload=exc.payload) from exc

    interno = retorno_carta_correcao_lib(bruto if isinstance(bruto, dict) else {})
    if not interno.get('ok'):
        raise FocusNFeError(
            interno.get('mensagem_sefaz') or 'SEFAZ rejeitou a carta de correção.',
            payload=interno,
        )
    doc.carta_correcao = texto
    doc.carta_correcao_em = timezone.now()
    doc.save(update_fields=['carta_correcao', 'carta_correcao_em', 'atualizado_em'])
    DocumentoFiscalEvento.objects.create(
        documento=doc, tipo='carta_correcao', descricao=texto, payload=interno,
    )
    return doc


def carta_correcao_documento(doc: DocumentoFiscal, texto: str):
    if doc.tipo != 'nfe':
        raise FocusNFeError('Carta de correção disponível apenas para NF-e.')
    cfg = get_or_create_config(doc.loja)
    return _carta_correcao_acbr_lib(doc, cfg, texto)


def processar_webhook(payload: dict, headers: dict | None = None, loja=None):
    ref = str(payload.get('ref') or '')
    status = str(payload.get('status') or '')
    evento = str(payload.get('event') or payload.get('evento') or 'nfe')
    doc = None
    if ref:
        qs = DocumentoFiscal.objects.filter(ref=ref)
        if loja:
            qs = qs.filter(loja=loja)
        doc = qs.select_related('loja').first()
        if doc and not loja:
            loja = doc.loja

    log = FiscalWebhookLog.objects.create(
        loja=loja,
        documento=doc,
        evento=evento,
        ref=ref,
        status_recebido=status,
        payload=payload,
        headers=headers or {},
    )
    if doc:
        try:
            _aplicar_retorno_focus(doc, payload)
            log.processado = True
            log.save(update_fields=['processado'])
        except Exception as exc:
            log.erro = str(exc)
            log.save(update_fields=['erro'])
    else:
        log.erro = 'Documento não encontrado para a ref informada.'
        log.save(update_fields=['erro'])
    return log


def testar_conexao_acbr(cfg: FiscalConfig | None = None) -> dict:
    from .acbr_client import AcbrApiError, client_from_fiscal_config, client_from_settings

    client = client_from_fiscal_config(cfg) if cfg is not None else client_from_settings()
    if client.client_id and not client.client_secret:
        raise AcbrApiError('Informe o Client Secret junto com o Client ID. O secret da ACBr só aparece uma vez no console.')
    if not client.credenciais_ok():
        raise AcbrApiError(
            'Informe o Client ID e o Client Secret da ACBr, ou configure ACBR_API_CLIENT_ID e ACBR_API_CLIENT_SECRET no .env.',
        )
    return client.testar_conexao()


def testar_status_acbr_lib(cfg: FiscalConfig) -> dict:
    from .acbr_lib_client import (
        AcbrLibClient,
        AcbrLibError,
        acbr_lib_habilitada,
        config_worker_from_fiscal,
    )

    if not acbr_lib_habilitada():
        raise AcbrLibError('ACBrLib desabilitada (defina ACBR_LIB_ENABLED=True no .env).')
    worker_cfg = config_worker_from_fiscal(cfg)
    if not (worker_cfg.get('pfx_path') or '').strip():
        raise AcbrLibError('Envie o certificado A1 (.pfx) antes de consultar o status SEFAZ.')
    health = AcbrLibClient().health()
    status = AcbrLibClient().status_servico(worker_cfg)
    return {
        'ok': True,
        'health': health,
        'status': status,
        'uf': worker_cfg.get('uf'),
        'ambiente': worker_cfg.get('ambiente'),
    }


def testar_conexao_focus(cfg: FiscalConfig) -> dict:
    if not cfg.focus_token:
        raise FocusNFeError('Informe o token Focus NFe antes de testar.')
    client = client_from_config(cfg)
    data = client.testar_autenticacao()
    hooks = data if isinstance(data, list) else data.get('hooks', data)
    qtd = len(hooks) if isinstance(hooks, list) else 0
    return {
        'ok': True,
        'ambiente': cfg.ambiente,
        'base_url': cfg.focus_base_url,
        'gatilhos_cadastrados': qtd,
        'resposta': data,
    }


def url_webhook_sistema(request) -> str:
    from django.urls import reverse

    path = reverse('fiscal_webhook_focus')
    return request.build_absolute_uri(path)


def registrar_gatilhos_focus(cfg: FiscalConfig, webhook_url: str, eventos: list[str] | None = None) -> list[dict]:
    if not cfg.focus_token:
        raise FocusNFeError('Configure o token Focus NFe.')
    if not webhook_url:
        raise FocusNFeError('Informe a URL pública do webhook.')
    cnpj = ''.join(c for c in (cfg.cnpj or '') if c.isdigit())
    if len(cnpj) != 14:
        raise FocusNFeError('CNPJ da loja é obrigatório para cadastrar gatilhos na Focus.')

    eventos = eventos or ['nfe', 'nfce_contingencia', 'inutilizacao']
    client = client_from_config(cfg)
    criados = []
    for event in eventos:
        body = {'event': event, 'url': webhook_url, 'cnpj': cnpj}
        try:
            ret = client.cadastrar_webhook(body)
            criados.append({'event': event, 'ok': True, 'retorno': ret})
        except FocusNFeError as exc:
            criados.append({'event': event, 'ok': False, 'erro': str(exc)})
    cfg.webhook_url_configurada = webhook_url
    cfg.save(update_fields=['webhook_url_configurada', 'atualizado_em'])
    return criados


def venda_ja_tem_documento_tipo(venda, tipo: str) -> bool:
    return DocumentoFiscal.objects.filter(
        venda=venda, tipo=tipo, status__in=_DOC_BLOQUEIA_REEMISSAO,
    ).exists()


def venda_foi_em_dinheiro(venda) -> bool:
    """True quando a venda foi liquidada em dinheiro (meio único ou só parcelas em dinheiro)."""
    meio = (getattr(venda, 'meio_liquidacao', None) or '').upper()
    if meio == 'DINHEIRO':
        return True
    liqs = list(venda.liquidacoes.all()) if hasattr(venda, 'liquidacoes') else []
    if liqs:
        return all((l.meio_liquidacao or '').upper() == 'DINHEIRO' for l in liqs)
    forma = (getattr(venda, 'forma_pagamento', None) or '').upper()
    return forma == 'DINHEIRO'


def buscar_vendas_elegiveis_lote(
    loja,
    *,
    tipo: str,
    data_de=None,
    data_ate=None,
    venda_ids=None,
    pular_ja_emitidas=True,
    pular_vendas_dinheiro=False,
    limite=LOTE_EMISSAO_MAX_VENDAS,
):
    """Vendas finalizadas, com itens, opcionalmente sem documento do mesmo tipo."""
    from app_pdv.models import ItemVenda, Venda

    qs = Venda.objects.filter(loja=loja, status__in=_STATUS_VENDA_FATURADA)
    qs = qs.filter(itens__isnull=False).distinct()
    if data_de:
        qs = qs.filter(data_venda__date__gte=data_de)
    if data_ate:
        qs = qs.filter(data_venda__date__lte=data_ate)
    if venda_ids:
        qs = qs.filter(pk__in=venda_ids)
    qs = qs.prefetch_related('liquidacoes').order_by('data_venda', 'id')
    elegiveis = []
    for venda in qs[: limite * 3]:
        if len(elegiveis) >= limite:
            break
        if not ItemVenda.objects.filter(venda=venda).exists():
            continue
        if pular_ja_emitidas and venda_ja_tem_documento_tipo(venda, tipo):
            continue
        if pular_vendas_dinheiro and venda_foi_em_dinheiro(venda):
            continue
        elegiveis.append(venda)
    return elegiveis


def processar_lote_emissao(loja, usuario, *, tipo, vendas, filtros_meta=None):
    """Emite documentos sequencialmente; persiste lote e itens para auditoria SaaS."""
    filtros_meta = filtros_meta or {}
    lote = LoteEmissaoFiscal.objects.create(
        loja=loja,
        tipo=tipo,
        status='processando',
        data_venda_de=filtros_meta.get('data_de'),
        data_venda_ate=filtros_meta.get('data_ate'),
        pular_ja_emitidas=filtros_meta.get('pular_ja_emitidas', True),
        total_solicitado=len(vendas),
        criado_por=usuario if getattr(usuario, 'is_authenticated', False) else None,
        observacao=filtros_meta.get('observacao', '')[:255],
    )
    if not vendas:
        lote.status = 'vazio'
        lote.finalizado_em = timezone.now()
        lote.save(update_fields=['status', 'finalizado_em'])
        return lote

    for venda in vendas:
        if venda.loja_id != loja.id:
            LoteEmissaoFiscalItem.objects.create(
                lote=lote, venda=venda, status='ignorado',
                mensagem='Venda de outra loja.',
            )
            lote.total_ignorado += 1
            continue
        if lote.pular_ja_emitidas and venda_ja_tem_documento_tipo(venda, tipo):
            LoteEmissaoFiscalItem.objects.create(
                lote=lote, venda=venda, status='ignorado',
                mensagem='Já existe documento autorizado ou em processamento para este tipo.',
            )
            lote.total_ignorado += 1
            continue
        item = LoteEmissaoFiscalItem.objects.create(lote=lote, venda=venda, status='pendente')
        try:
            doc = emitir_documento(loja, usuario, tipo=tipo, venda=venda)
            item.documento = doc
            if doc.status == 'autorizado':
                item.status = 'autorizado'
                lote.total_autorizado += 1
            elif doc.status == 'processando':
                item.status = 'processando'
            else:
                item.status = 'erro'
                item.mensagem = doc.mensagem_sefaz or doc.status
                lote.total_erro += 1
            item.save(update_fields=['documento', 'status', 'mensagem'])
        except FocusNFeError as exc:
            # emitir_documento já captura a maioria dos erros; fallback residual.
            item.status = 'erro'
            item.mensagem = str(exc)
            item.save(update_fields=['status', 'mensagem'])
            lote.total_erro += 1

    if lote.total_autorizado + lote.total_erro + lote.total_ignorado == 0:
        lote.status = 'vazio'
    elif lote.total_erro == 0:
        lote.status = 'concluido'
    elif lote.total_autorizado == 0 and lote.total_erro > 0:
        lote.status = 'parcial'
    else:
        lote.status = 'parcial'
    lote.finalizado_em = timezone.now()
    lote.save(
        update_fields=[
            'status', 'total_autorizado', 'total_erro', 'total_ignorado', 'finalizado_em',
        ],
    )
    return lote


def processar_lote_avulso_emissao(
    loja,
    usuario,
    *,
    produto,
    quantidade_total: float,
    quantidade_por_cupom: float,
    preco_unitario: float,
    desconto_unitario: float = 0,
    forma_pagamento: str = '99',
    **avulso_extra,
):
    """Divide quantidade total em vários cupons NFC-e (padrão NetFiscal)."""
    import math

    if quantidade_por_cupom <= 0:
        raise FocusNFeError('Quantidade por cupom deve ser maior que zero.')
    if produto.loja_id != loja.id:
        raise FocusNFeError('Produto não pertence à loja atual.')

    q_total = float(quantidade_total)
    q_cupom = float(quantidade_por_cupom)
    n_cupons = max(1, int(math.ceil(q_total / q_cupom)))
    lote = LoteEmissaoFiscal.objects.create(
        loja=loja,
        tipo='nfce',
        modo='avulso',
        status='processando',
        total_solicitado=n_cupons,
        observacao=f'Lote avulso — {produto.nome_venda} ({q_total} un / {q_cupom} por cupom)'[:255],
        criado_por=usuario if getattr(usuario, 'is_authenticated', False) else None,
    )
    restante = q_total
    for _ in range(n_cupons):
        qtd = min(q_cupom, restante)
        restante = max(0, restante - qtd)
        desconto_cupom = round(float(desconto_unitario or 0) * qtd, 2)
        item = LoteEmissaoFiscalItem.objects.create(
            lote=lote, venda=None, produto=produto,
            quantidade_emitida=qtd, status='pendente',
        )
        try:
            doc = emitir_documento(
                loja, usuario,
                tipo='nfce',
                avulso={
                    'produto': produto,
                    'quantidade': qtd,
                    'preco_unitario': float(preco_unitario),
                    'forma_pagamento': forma_pagamento,
                    'valor_desconto': desconto_cupom,
                    **avulso_extra,
                },
            )
            item.documento = doc
            if doc.status == 'autorizado':
                item.status = 'autorizado'
                lote.total_autorizado += 1
            elif doc.status == 'processando':
                item.status = 'processando'
            else:
                item.status = 'erro'
                item.mensagem = doc.mensagem_sefaz or doc.status
                lote.total_erro += 1
            item.save(update_fields=['documento', 'status', 'mensagem'])
        except FocusNFeError as exc:
            item.status = 'erro'
            item.mensagem = str(exc)
            item.save(update_fields=['status', 'mensagem'])
            lote.total_erro += 1

    if lote.total_erro == 0 and lote.total_autorizado > 0:
        lote.status = 'concluido'
    elif lote.total_autorizado == 0:
        lote.status = 'parcial' if lote.total_erro else 'vazio'
    else:
        lote.status = 'parcial'
    lote.finalizado_em = timezone.now()
    lote.save(update_fields=['status', 'total_autorizado', 'total_erro', 'finalizado_em'])
    return lote


def listar_gatilhos_focus(cfg: FiscalConfig):
    if not cfg.focus_token:
        return []
    client = client_from_config(cfg)
    data = client.listar_webhooks()
    if isinstance(data, list):
        return data
    return data.get('hooks', []) if isinstance(data, dict) else []
