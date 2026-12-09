"""Converte o payload interno (formato Focus) para INI da ACBrLibNFe."""
from __future__ import annotations

import random
import re
from datetime import datetime

from django.utils import timezone

from .nfe_catalog import codigo_uf_ibge, grupo_combustivel_xml

_HOMOLOG_XPROD = 'NOTA FISCAL EMITIDA EM AMBIENTE DE HOMOLOGACAO - SEM VALOR FISCAL'
_TPAG_COM_CARTAO = {'03', '04', '17'}

# SEFAZ TString: [!-ÿ]… — só Latin-1; traços tipográficos (— –) quebram xLgr/xCpl/xNome.
_SEFAZ_CHAR_MAP = str.maketrans({
    '\u2014': '-',  # —
    '\u2013': '-',  # –
    '\u2212': '-',  # −
    '\u2018': "'",
    '\u2019': "'",
    '\u201c': '"',
    '\u201d': '"',
    '\u2026': '...',
    '\u00a0': ' ',  # nbsp
    '\t': ' ',
    '\r': ' ',
    '\n': ' ',
})


def _texto_sefaz(value, *, max_len: int = 60, default: str = '') -> str:
    """Normaliza texto para o pattern TString da NF-e (Latin-1, sem espaços nas pontas)."""
    texto = str(value or '').translate(_SEFAZ_CHAR_MAP)
    # Remove caracteres fora de U+0020..U+00FF (mantém espaço e Latin-1).
    texto = ''.join(ch for ch in texto if 0x20 <= ord(ch) <= 0xFF)
    texto = re.sub(r' +', ' ', texto).strip()
    if not texto:
        return (default or '')[:max_len]
    return texto[:max_len]


def _num(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _digitos(value) -> str:
    return ''.join(c for c in str(value or '') if c.isdigit())


def _fmt_money(value) -> str:
    return f'{_num(value):.2f}'


def _fmt_qtd(value) -> str:
    return f'{_num(value, 1):.4f}'.rstrip('0').rstrip('.') if '.' in f'{_num(value, 1):.4f}' else f'{_num(value, 1):.0f}'


def _fmt_vun(value) -> str:
    s = f'{_num(value):.10f}'.rstrip('0').rstrip('.')
    return s if s else '0'


def _fmt_pct(value) -> str:
    return f'{_num(value):.4f}'


def _icms_do_item(item: dict) -> dict:
    origem = str(item.get('icms_origem') or '0')[:1]
    cst = _digitos(item.get('icms_situacao_tributaria') or '102')[:3] or '102'
    icms = {'orig': origem}
    if len(cst) == 3:
        icms['CSOSN'] = cst
    else:
        icms['CST'] = cst.zfill(2)
    if cst.zfill(2) == '61':
        qbc = item.get('icms_base_calculo_mono_retido')
        adrem = item.get('icms_aliquota_retido')
        vicms = item.get('icms_valor_mono_retido')
        if qbc is not None and qbc != '':
            icms['qBCMonoRet'] = _fmt_qtd(qbc)
        if adrem is not None and adrem != '':
            icms['adRemICMSRet'] = _fmt_pct(adrem)
        if vicms is not None and vicms != '':
            icms['vICMSMonoRet'] = _fmt_money(vicms)
    return icms


def _secoes_combustivel(item: dict, idx: str) -> list[str]:
    comb = grupo_combustivel_xml(item)
    if not comb:
        return []
    origens = list(comb.get('origComb') or [])
    pairs = {}
    for chave, valor in comb.items():
        if chave == 'origComb':
            continue
        if chave in ('pGLP', 'pGNn', 'pGNi'):
            pairs[chave] = _fmt_pct(valor)
        elif chave == 'vPart':
            pairs[chave] = _fmt_money(valor)
        else:
            pairs[chave] = valor
    secoes = [_section(f'Combustivel{idx}', pairs)]
    for j, orig in enumerate(origens, start=1):
        secoes.append(_section(f'origComb{idx}{j:02d}', {
            'indImport': str(int(orig.get('indImport') or 0)),
            'cUFOrig': str(orig.get('cUFOrig') or ''),
            'pOrig': _fmt_pct(orig.get('pOrig')),
        }))
    return secoes


def _dh_emi(payload: dict) -> str:
    """Data/hora local (Brasil). Contêiner em UTC sem TZ gera dhEmi atrasada na SEFAZ (cStat 704)."""
    from zoneinfo import ZoneInfo

    tz_br = ZoneInfo('America/Sao_Paulo')
    raw = payload.get('data_emissao') or ''
    if raw:
        try:
            dt = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
            if timezone.is_naive(dt):
                dt = timezone.make_aware(dt, timezone.get_current_timezone())
            return timezone.localtime(dt, tz_br).strftime('%d/%m/%Y %H:%M:%S')
        except (TypeError, ValueError):
            pass
    return timezone.localtime(timezone.now(), tz_br).strftime('%d/%m/%Y %H:%M:%S')


def _ini_escape(value) -> str:
    return str(value or '').replace('\n', ' ').replace('\r', ' ')


def _section(name: str, pairs: dict) -> str:
    lines = [f'[{name}]']
    for k, v in pairs.items():
        if v is None or v == '':
            continue
        lines.append(f'{k}={_ini_escape(v)}')
    return '\n'.join(lines)


def _secoes_transporte(payload: dict) -> list[str]:
    tr = payload.get('transportador') or {}
    mod = str(int(payload.get('modalidade_frete') or 9))
    transp = {'modFrete': mod}
    # SEFAZ 845: grupo transporta (CNPJ/xNome/…) é proibido com modFrete=9.
    if mod != '9':
        cnpj = _digitos(tr.get('cnpj') or tr.get('CNPJ') or tr.get('CNPJCPF'))
        if cnpj:
            transp['CNPJCPF'] = cnpj
        nome = _texto_sefaz(tr.get('nome') or tr.get('xNome'))
        if nome:
            transp['xNome'] = nome
        ie = _digitos(tr.get('inscricao_estadual') or tr.get('IE') or tr.get('ie'))
        if ie:
            transp['IE'] = ie
        ender = _texto_sefaz(tr.get('endereco') or tr.get('xEnder'))
        if ender:
            transp['xEnder'] = ender
        mun = _texto_sefaz(tr.get('municipio') or tr.get('xMun'))
        if mun:
            transp['xMun'] = mun
        uf = (tr.get('uf') or tr.get('UF') or '')[:2].upper()
        if uf:
            transp['UF'] = uf
    secoes = [_section('Transportador', transp)]
    for i, vol in enumerate(payload.get('volumes') or [], start=1):
        pairs = {}
        q = vol.get('quantidade')
        if q:
            pairs['qVol'] = str(int(q))
        if vol.get('especie'):
            pairs['esp'] = _texto_sefaz(vol['especie'])
        if vol.get('marca'):
            pairs['marca'] = _texto_sefaz(vol['marca'])
        if vol.get('numeracao'):
            pairs['nVol'] = _texto_sefaz(vol['numeracao'])
        if vol.get('peso_liquido'):
            pairs['pesoL'] = f'{float(vol["peso_liquido"]):.3f}'
        if vol.get('peso_bruto'):
            pairs['pesoB'] = f'{float(vol["peso_bruto"]):.3f}'
        if pairs:
            secoes.append(_section(f'Volume{i:03d}', pairs))
    placa = (tr.get('placa') or '').strip().upper().replace('-', '')
    if placa and mod != '9':
        veic = {'placa': placa[:7]}
        uf_v = (tr.get('uf_veiculo') or '').strip().upper()[:2]
        if uf_v:
            veic['UF'] = uf_v
        antt = (tr.get('codigo_antt') or '').strip()
        if antt:
            veic['RNTC'] = antt[:20]
        secoes.append(_section('Veiculo', veic))
    return secoes


def montar_ini_nfe(
    cfg,
    payload: dict,
    *,
    tipo: str,
    numero: int,
    serie: int,
) -> str:
    """Gera texto INI (modelo ACBr) para NF-e/NFC-e a partir do payload interno."""
    itens = list(payload.get('items') or [])
    if not itens:
        raise ValueError('A nota não tem itens para enviar à ACBrLib.')

    homologacao = cfg.ambiente != 'producao'
    cnpj = _digitos(payload.get('cnpj_emitente') or cfg.cnpj)
    if len(cnpj) != 14:
        raise ValueError('CNPJ do emitente inválido ou não configurado.')
    ibge = _digitos(cfg.codigo_ibge)
    if len(ibge) != 7:
        raise ValueError('Informe o código IBGE do município em Config. Fiscal antes de emitir.')
    uf = (cfg.uf or 'RJ').upper()[:2]
    cuf = codigo_uf_ibge(uf)
    modelo = '55' if tipo == 'nfe' else '65'
    cnf = f'{random.randint(10000000, 99999999)}'

    sections: list[str] = []
    sections.append(_section('infNFe', {'versao': '4.00'}))
    sections.append(_section('Identificacao', {
        'cNF': cnf,
        'natOp': (payload.get('natureza_operacao') or 'VENDA')[:60],
        'indPag': '0',
        'mod': modelo,
        'serie': str(int(serie or 1)),
        'nNF': str(int(numero)),
        'dhEmi': _dh_emi(payload),
        'tpNF': '1',
        'idDest': str(int(payload.get('local_destino') or 1)),
        'tpAmb': '1' if not homologacao else '2',
        'tpImp': '1' if tipo == 'nfe' else '4',
        'tpEmis': '9' if payload.get('forma_emissao') == 'offline' else '1',
        'finNFe': str(int(payload.get('finalidade_emissao') or 1)),
        'indFinal': '1',
        'indPres': str(int(payload.get('presenca_comprador') or 1)),
        'procEmi': '0',
        'cMunFG': ibge,
        'verProc': 'OneiraPDV',
    }))
    fone = _digitos(
        payload.get('fone_emitente')
        or payload.get('telefone_emitente')
        or getattr(cfg, 'telefone', '')
        or getattr(getattr(cfg, 'loja', None), 'whatsapp_numero_empresa', '')
    )
    emitente = {
        'CRT': str(cfg.crt or '1'),
        'CNPJCPF': cnpj,
        'xNome': _texto_sefaz(cfg.razao_social or cfg.nome_fantasia, default='EMITENTE'),
        'xFant': _texto_sefaz(cfg.nome_fantasia or cfg.razao_social),
        'IE': _digitos(cfg.inscricao_estadual) or 'ISENTO',
        'IM': _digitos(cfg.inscricao_municipal),
        'CNAE': _digitos(cfg.cnae),
        'xLgr': _texto_sefaz(cfg.logradouro, default='NAO INFORMADO'),
        'nro': _texto_sefaz(cfg.numero, default='S/N', max_len=60),
        'xCpl': _texto_sefaz(cfg.complemento),
        'xBairro': _texto_sefaz(cfg.bairro, default='CENTRO'),
        'cMun': ibge,
        'xMun': _texto_sefaz(cfg.municipio),
        'cUF': cuf,
        'UF': uf,
        'CEP': _digitos(cfg.cep).zfill(8)[:8],
        'cPais': '1058',
        'xPais': 'BRASIL',
    }
    if fone:
        emitente['Fone'] = fone[-11:] if len(fone) > 11 else fone
    sections.append(_section('Emitente', emitente))

    cpf = _digitos(payload.get('cpf_destinatario'))
    cnpj_dest = _digitos(payload.get('cnpj_destinatario'))
    nome_dest = _texto_sefaz(payload.get('nome_destinatario'))
    dest_pairs: dict = {}
    if len(cpf) == 11:
        dest_pairs['CNPJCPF'] = cpf
    elif len(cnpj_dest) == 14:
        dest_pairs['CNPJCPF'] = cnpj_dest
    if dest_pairs or nome_dest or tipo == 'nfe':
        dest_pairs['xNome'] = nome_dest or 'CONSUMIDOR NAO IDENTIFICADO'
        dest_pairs['indIEDest'] = str(int(payload.get('indicador_inscricao_estadual_destinatario') or 9))
        ie_dest = _digitos(payload.get('inscricao_estadual_destinatario'))
        if ie_dest:
            dest_pairs['IE'] = ie_dest
        if payload.get('logradouro_destinatario') or tipo == 'nfe':
            dest_pairs.update({
                'xLgr': _texto_sefaz(
                    payload.get('logradouro_destinatario') or payload.get('logradouro'),
                    default='NAO INFORMADO',
                ),
                'nro': _texto_sefaz(
                    payload.get('numero_destinatario') or payload.get('numero'),
                    default='S/N',
                ),
                'xBairro': _texto_sefaz(
                    payload.get('bairro_destinatario') or payload.get('bairro'),
                    default='CENTRO',
                ),
                'cMun': _digitos(payload.get('codigo_municipio_destinatario') or payload.get('codigo_municipio') or ibge)[:7],
                'xMun': _texto_sefaz(
                    payload.get('municipio_destinatario') or payload.get('municipio') or cfg.municipio,
                ),
                'UF': (payload.get('uf_destinatario') or payload.get('uf') or uf)[:2].upper(),
                'CEP': _digitos(payload.get('cep_destinatario') or payload.get('cep') or cfg.cep).zfill(8)[:8],
                'cPais': '1058',
                'xPais': 'BRASIL',
            })
            x_cpl = _texto_sefaz(
                payload.get('complemento_destinatario') or payload.get('complemento'),
            )
            if x_cpl:
                dest_pairs['xCpl'] = x_cpl
        sections.append(_section('Destinatario', dest_pairs))

    v_prod = 0.0
    v_desc = 0.0
    v_outro = 0.0
    v_icms_mono_ret = 0.0
    q_icms_mono_ret = 0.0
    for i, item in enumerate(itens, start=1):
        idx = f'{i:03d}'
        qtd = _num(item.get('quantidade_comercial'), 1) or 1
        v_unit = _num(item.get('valor_unitario_comercial'))
        bruto = round(_num(item.get('valor_bruto'), qtd * v_unit), 2)
        desc = round(_num(item.get('valor_desconto')), 2)
        outro = round(_num(item.get('valor_outras_despesas')), 2)
        v_prod += bruto
        v_desc += desc
        v_outro += outro
        unidade = (item.get('unidade_comercial') or 'UN').upper()[:6]
        descricao_real = _texto_sefaz(item.get('descricao'), max_len=120, default='PRODUTO')
        descricao = descricao_real
        if homologacao and i == 1:
            descricao = _HOMOLOG_XPROD
        ncm = _digitos(item.get('codigo_ncm')).zfill(8)[:8] or '00000000'
        u_trib = (item.get('unidade_tributavel') or unidade).upper()[:6]
        v_un_trib = item.get('valor_unitario_tributavel')
        ean = str(item.get('codigo_ean') or 'SEM GTIN').strip() or 'SEM GTIN'
        prod = {
            'cProd': str(item.get('codigo_produto') or i)[:60],
            'cEAN': ean[:14],
            'xProd': descricao,
            'NCM': ncm,
            'CFOP': _digitos(item.get('cfop') or '5102')[:4] or '5102',
            'uCom': unidade,
            'qCom': _fmt_qtd(qtd),
            'vUnCom': _fmt_money(v_unit),
            'vProd': _fmt_money(bruto),
            'cEANTrib': ean[:14],
            'uTrib': u_trib,
            'qTrib': _fmt_qtd(item.get('quantidade_tributavel') or qtd),
            'vUnTrib': _fmt_vun(v_un_trib if v_un_trib not in (None, '') else v_unit),
            'indTot': '1',
        }
        cest = _digitos(item.get('cest'))
        if cest:
            prod['CEST'] = cest[:7]
        if desc > 0:
            prod['vDesc'] = _fmt_money(desc)
        if outro > 0:
            prod['vOutro'] = _fmt_money(outro)
        if homologacao and i == 1 and descricao_real:
            prod['infAdProd'] = descricao_real[:500]
        sections.append(_section(f'Produto{idx}', prod))
        sections.extend(_secoes_combustivel(item, idx))
        v_icms_mono_ret += _num(item.get('icms_valor_mono_retido'))
        q_icms_mono_ret += _num(item.get('icms_base_calculo_mono_retido'))
        sections.append(_section(f'ICMS{idx}', _icms_do_item(item)))

        for trib, key in (('PIS', 'pis'), ('COFINS', 'cofins')):
            cst_t = _digitos(item.get(f'{key}_situacao_tributaria') or '49').zfill(2)[:2]
            sections.append(_section(f'{trib}{idx}', {
                'CST': cst_t,
                'vBC': '0.00',
                f'p{trib}': '0.00',
                f'v{trib}': '0.00',
            }))

    if not v_desc:
        v_desc = round(_num(payload.get('valor_desconto')), 2)
    if not v_outro:
        v_outro = round(_num(payload.get('valor_outras_despesas')), 2)
    v_nf = round(max(v_prod - v_desc + v_outro, 0), 2)

    total = {
        'vBC': '0.00',
        'vICMS': '0.00',
        'vICMSDeson': '0.00',
        'vBCST': '0.00',
        'vST': '0.00',
        'vProd': _fmt_money(v_prod),
        'vFrete': _fmt_money(payload.get('valor_frete')),
        'vSeg': '0.00',
        'vDesc': _fmt_money(v_desc),
        'vII': '0.00',
        'vIPI': '0.00',
        'vPIS': '0.00',
        'vCOFINS': '0.00',
        'vOutro': _fmt_money(v_outro),
        'vNF': _fmt_money(v_nf),
        'vTotTrib': '0.00',
    }
    if q_icms_mono_ret:
        total['qBCMonoRet'] = _fmt_qtd(q_icms_mono_ret)
    if v_icms_mono_ret:
        total['vICMSMonoRet'] = _fmt_money(v_icms_mono_ret)
    sections.append(_section('Total', total))
    if tipo == 'nfe':
        from .focus_payload import aplicar_transportador_combustivel
        aplicar_transportador_combustivel(cfg, payload)
    sections.extend(_secoes_transporte(payload))

    pagamentos = list(payload.get('formas_pagamento') or [])
    if not pagamentos:
        pagamentos = [{'forma_pagamento': '01', 'valor_pagamento': v_nf}]
    for i, pag in enumerate(pagamentos, start=1):
        tpag = str(pag.get('forma_pagamento') or '01').zfill(2)[:2]
        if tpag == '90':
            pairs = {'tPag': '90', 'vPag': '0.00', 'indPag': '0'}
        else:
            pairs = {
                'tPag': tpag,
                'vPag': _fmt_money(pag.get('valor_pagamento') or v_nf),
                'indPag': '0',
            }
            if tpag == '99':
                pairs['xPag'] = (str(pag.get('descricao_pagamento') or 'Outros').strip() or 'Outros')[:60]
            if tpag in _TPAG_COM_CARTAO:
                pairs['tpIntegra'] = '2'
        sections.append(_section(f'pag{i:03d}', pairs))

    return '\n\n'.join(sections) + '\n'
