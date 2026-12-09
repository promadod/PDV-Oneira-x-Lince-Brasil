"""Consulta CNPJ via worker ACBrLibConsultaCNPJ."""
from __future__ import annotations

import json
import re

from .acbr_lib_client import AcbrLibError, client_from_settings

PROVEDORES = (
    (1, 'BrasilAPI'),
    (2, 'ReceitaWS'),
    (3, 'CNPJ.ws'),
)

# Ordem de exibição; o restante da resposta entra depois, na ordem original.
CAMPOS = (
    ('RazaoSocial', 'Razão social'),
    ('Fantasia', 'Nome fantasia'),
    ('EmpresaTipo', 'Tipo'),
    ('Abertura', 'Abertura'),
    ('Situacao', 'Situação'),
    ('CapitalSocial', 'Capital social'),
    ('NaturezaJuridica', 'Natureza jurídica'),
    ('CNAE1', 'CNAE principal'),
    ('CNAE2', 'CNAE secundário'),
    ('InscricaoEstadual', 'Inscrição estadual'),
    ('Endereco', 'Endereço'),
    ('Numero', 'Número'),
    ('Complemento', 'Complemento'),
    ('Bairro', 'Bairro'),
    ('Cidade', 'Cidade'),
    ('UF', 'UF'),
    ('CEP', 'CEP'),
    ('Email', 'E-mail'),
    ('Telefone', 'Telefone'),
)


def parse_resposta(texto: str) -> dict[str, str]:
    """Converte INI [Consulta] ou JSON da Lib em dict plano."""
    texto = (texto or '').strip()
    if not texto:
        return {}
    if texto.startswith('{'):
        try:
            data = json.loads(texto)
        except json.JSONDecodeError:
            data = {}
        if isinstance(data, dict):
            bloco = data.get('Consulta') if isinstance(data.get('Consulta'), dict) else data
            return {str(k): '' if v is None else str(v) for k, v in bloco.items()}
    dados: dict[str, str] = {}
    secao = ''
    for linha in texto.splitlines():
        raw = linha.strip()
        if not raw or raw.startswith(';'):
            continue
        if raw.startswith('[') and raw.endswith(']'):
            secao = raw[1:-1].strip()
            continue
        if '=' not in raw:
            continue
        chave, _, valor = raw.partition('=')
        chave, valor = chave.strip(), valor.strip()
        if secao and secao.lower() != 'consulta':
            chave = f'{secao}.{chave}'
        dados[chave] = valor
    return dados


def rotulos_dados(dados: dict) -> list[tuple[str, str, str]]:
    """[(chave, rótulo, valor)] com campos conhecidos primeiro e o restante depois."""
    dados = {str(k): '' if v is None else str(v) for k, v in (dados or {}).items()}
    vistos = set()
    linhas: list[tuple[str, str, str]] = []
    for chave, rotulo in CAMPOS:
        if chave in dados:
            linhas.append((chave, rotulo, dados[chave]))
            vistos.add(chave)
    for chave, valor in dados.items():
        if chave not in vistos:
            linhas.append((chave, chave, valor))
    return linhas


def _digitos(value: str) -> str:
    return re.sub(r'\D', '', value or '')


def fmt_cnpj(value: str) -> str:
    d = _digitos(value)
    if len(d) == 14:
        return f'{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}'
    return value or ''


def fmt_cep(value: str) -> str:
    d = _digitos(value)
    if len(d) == 8:
        return f'{d[:5]}-{d[5:]}'
    return value or ''


def fmt_data(value: str) -> str:
    raw = (value or '').strip()
    if 'T' in raw:
        raw = raw.split('T', 1)[0]
    m = re.match(r'^(\d{4})-(\d{2})-(\d{2})', raw)
    if m:
        return f'{m.group(3)}/{m.group(2)}/{m.group(1)}'
    return value or ''


def fmt_capital(value) -> str:
    texto = str(value or '').strip()
    if not texto:
        return ''
    try:
        numero = float(texto.replace('.', '').replace(',', '.')) if ',' in texto and '.' in texto else float(texto.replace(',', '.'))
    except (TypeError, ValueError):
        return texto
    return f'R$ {numero:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')


def split_cnaes(texto: str) -> list[dict[str, str]]:
    raw = (texto or '').strip()
    if not raw:
        return []
    partes = re.split(r'[\n;]+|(?=\d{7}\s)', raw)
    itens: list[dict[str, str]] = []
    for parte in partes:
        parte = re.sub(r'\s+', ' ', parte).strip(' -')
        if not parte:
            continue
        m = re.match(r'^(\d{7})\s*(.*)$', parte)
        if m:
            itens.append({'codigo': m.group(1), 'descricao': m.group(2).strip()})
        else:
            itens.append({'codigo': '', 'descricao': parte})
    return itens


def _get(dados: dict, *chaves: str) -> str:
    for chave in chaves:
        val = dados.get(chave)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ''


def montar_ficha(resultado: dict) -> dict:
    """Estrutura o retorno da Lib para o card da tela."""
    dados = {str(k): '' if v is None else str(v) for k, v in (resultado.get('dados') or {}).items()}
    usados = {
        'RazaoSocial', 'Fantasia', 'EmpresaTipo', 'Abertura', 'Situacao',
        'CapitalSocial', 'NaturezaJuridica', 'CNAE1', 'CNAE2', 'InscricaoEstadual',
        'Endereco', 'Numero', 'Complemento', 'Bairro', 'Cidade', 'UF', 'CEP',
        'Email', 'Telefone',
    }
    situacao = _get(dados, 'Situacao')
    situacao_up = situacao.upper()
    endereco_partes = [p for p in (
        _get(dados, 'Endereco'),
        _get(dados, 'Numero'),
        _get(dados, 'Complemento'),
    ) if p]
    cidade_uf = ' / '.join(p for p in (_get(dados, 'Cidade'), _get(dados, 'UF')) if p)
    extras = [
        (chave, chave, valor)
        for chave, valor in dados.items()
        if chave not in usados and str(valor).strip()
    ]
    return {
        'cnpj_fmt': fmt_cnpj(resultado.get('cnpj') or ''),
        'provedor_nome': resultado.get('provedor_nome') or '',
        'razao': _get(dados, 'RazaoSocial') or 'Empresa não identificada',
        'fantasia': _get(dados, 'Fantasia'),
        'tipo': _get(dados, 'EmpresaTipo'),
        'situacao': situacao or '—',
        'situacao_ok': situacao_up in ('ATIVA', 'ATIVO'),
        'abertura': fmt_data(_get(dados, 'Abertura')),
        'capital': fmt_capital(_get(dados, 'CapitalSocial')),
        'natureza': _get(dados, 'NaturezaJuridica'),
        'ie': _get(dados, 'InscricaoEstadual'),
        'logradouro': ', '.join(endereco_partes),
        'bairro': _get(dados, 'Bairro'),
        'cidade_uf': cidade_uf,
        'cep': fmt_cep(_get(dados, 'CEP')),
        'email': _get(dados, 'Email'),
        'telefone': _get(dados, 'Telefone'),
        'cnae_principal': (split_cnaes(_get(dados, 'CNAE1')) or [{'codigo': '', 'descricao': _get(dados, 'CNAE1')}])[0] if _get(dados, 'CNAE1') else None,
        'cnaes_secundarios': split_cnaes(_get(dados, 'CNAE2')),
        'extras': extras,
        'texto': resultado.get('texto') or '',
        'tem_endereco': bool(endereco_partes or _get(dados, 'Bairro') or cidade_uf or _get(dados, 'CEP')),
        'tem_contato': bool(_get(dados, 'Email') or _get(dados, 'Telefone')),
    }


def _nome_provedor(provedor: int) -> str:
    return dict(PROVEDORES).get(int(provedor or 1), f'Provedor {provedor}')


def _consultar_brasilapi(cnpj: str) -> dict:
    """Fallback HTTP quando o worker ACBrLib (:8091) não está no ar (ex.: runserver local)."""
    import requests

    url = f'https://brasilapi.com.br/api/cnpj/v1/{cnpj}'
    resp = requests.get(url, timeout=20)
    if resp.status_code == 404:
        raise AcbrLibError('CNPJ não encontrado na BrasilAPI.', status_code=404)
    if resp.status_code >= 400:
        raise AcbrLibError(
            f'BrasilAPI HTTP {resp.status_code}: {(resp.text or "")[:200]}',
            status_code=resp.status_code,
        )
    data = resp.json() if resp.content else {}
    if not isinstance(data, dict):
        raise AcbrLibError('Resposta inválida da BrasilAPI.')
    telefone = ' '.join(
        p for p in [str(data.get('ddd_telefone_1') or '').strip(), str(data.get('ddd_telefone_2') or '').strip()] if p
    )
    cnae = data.get('cnae_fiscal')
    cnae_desc = data.get('cnae_fiscal_descricao') or ''
    cnae1 = f'{cnae} {cnae_desc}'.strip() if cnae else cnae_desc
    secundarios = data.get('cnaes_secundarios') or []
    cnae2_parts = []
    for item in secundarios:
        if isinstance(item, dict):
            cnae2_parts.append(f'{item.get("codigo") or ""} {item.get("descricao") or ""}'.strip())
        else:
            cnae2_parts.append(str(item))
    dados = {
        'RazaoSocial': data.get('razao_social') or data.get('nome_fantasia') or '',
        'Fantasia': data.get('nome_fantasia') or '',
        'EmpresaTipo': data.get('descricao_identificador_matriz_filial') or data.get('descricao_tipo_logradouro') or '',
        'Abertura': data.get('data_inicio_atividade') or '',
        'Situacao': data.get('descricao_situacao_cadastral') or '',
        'CapitalSocial': str(data.get('capital_social') or ''),
        'NaturezaJuridica': data.get('natureza_juridica') or '',
        'CNAE1': cnae1,
        'CNAE2': '\n'.join(p for p in cnae2_parts if p),
        'InscricaoEstadual': '',
        'Endereco': ' '.join(
            p for p in [data.get('descricao_tipo_logradouro') or '', data.get('logradouro') or ''] if p
        ).strip() or (data.get('logradouro') or ''),
        'Numero': str(data.get('numero') or ''),
        'Complemento': data.get('complemento') or '',
        'Bairro': data.get('bairro') or '',
        'Cidade': data.get('municipio') or '',
        'UF': (data.get('uf') or '')[:2].upper(),
        'CEP': _digitos(str(data.get('cep') or '')),
        'Email': data.get('email') or '',
        'Telefone': telefone,
    }
    return {
        'ok': True,
        'cnpj': cnpj,
        'provedor': 1,
        'provedor_nome': 'BrasilAPI (HTTP)',
        'dados': dados,
        'texto': '',
        'fonte': 'brasilapi_http',
    }


def _consultar_receitaws(cnpj: str) -> dict:
    import requests

    url = f'https://www.receitaws.com.br/v1/cnpj/{cnpj}'
    resp = requests.get(url, timeout=25, headers={'Accept': 'application/json'})
    if resp.status_code >= 400:
        raise AcbrLibError(
            f'ReceitaWS HTTP {resp.status_code}: {(resp.text or "")[:200]}',
            status_code=resp.status_code,
        )
    data = resp.json() if resp.content else {}
    if not isinstance(data, dict):
        raise AcbrLibError('Resposta inválida da ReceitaWS.')
    if (data.get('status') or '').upper() == 'ERROR':
        raise AcbrLibError(data.get('message') or 'CNPJ não encontrado na ReceitaWS.')
    dados = {
        'RazaoSocial': data.get('nome') or '',
        'Fantasia': data.get('fantasia') or '',
        'EmpresaTipo': data.get('tipo') or '',
        'Abertura': data.get('abertura') or '',
        'Situacao': data.get('situacao') or '',
        'CapitalSocial': str(data.get('capital_social') or ''),
        'NaturezaJuridica': data.get('natureza_juridica') or '',
        'CNAE1': data.get('atividade_principal', [{}])[0].get('text', '') if isinstance(data.get('atividade_principal'), list) and data.get('atividade_principal') else '',
        'CNAE2': '',
        'InscricaoEstadual': '',
        'Endereco': data.get('logradouro') or '',
        'Numero': str(data.get('numero') or ''),
        'Complemento': data.get('complemento') or '',
        'Bairro': data.get('bairro') or '',
        'Cidade': data.get('municipio') or '',
        'UF': (data.get('uf') or '')[:2].upper(),
        'CEP': _digitos(str(data.get('cep') or '')),
        'Email': data.get('email') or '',
        'Telefone': data.get('telefone') or '',
    }
    return {
        'ok': True,
        'cnpj': cnpj,
        'provedor': 2,
        'provedor_nome': 'ReceitaWS (HTTP)',
        'dados': dados,
        'texto': '',
        'fonte': 'receitaws_http',
    }


def consultar_http(cnpj: str, provedor: int = 1) -> dict:
    """Consulta pública sem worker ACBrLib (útil no Windows/runserver local)."""
    digitos = _digitos(cnpj)
    if len(digitos) != 14:
        raise AcbrLibError('Informe um CNPJ com 14 dígitos.')
    provedor = int(provedor or 1)
    if provedor == 2:
        return _consultar_receitaws(digitos)
    # 1 BrasilAPI e 3 CNPJ.ws (sem chave) → BrasilAPI
    return _consultar_brasilapi(digitos)


def _worker_cnpj_disponivel() -> bool:
    """Health rápido do sidecar; evita retry/log barulhento no runserver local sem :8091."""
    import requests

    from .acbr_lib_client import worker_base_url

    try:
        resp = requests.get(f'{worker_base_url()}/health', timeout=1.2)
        return resp.status_code < 500
    except requests.RequestException:
        return False


def consultar(cnpj: str, provedor: int = 1) -> dict:
    """Tenta worker ACBrLib; se :8091 estiver fora, usa BrasilAPI/ReceitaWS via HTTP."""
    import logging

    digitos = _digitos(cnpj)
    if _worker_cnpj_disponivel():
        try:
            return client_from_settings().consultar_cnpj(digitos, provedor)
        except AcbrLibError as exc:
            msg = str(exc).lower()
            conexao = (
                'conexão' in msg or 'conexao' in msg or 'inacess' in msg
                or 'refused' in msg or '10061' in msg or 'failed to establish' in msg
            )
            if not conexao and getattr(exc, 'status_code', None) not in (None, 502, 503, 504):
                raise
            logging.getLogger(__name__).warning(
                'Worker ACBrLib falhou na consulta CNPJ; fallback HTTP provedor=%s (%s)',
                provedor, exc,
            )
    else:
        logging.getLogger(__name__).info(
            'Worker ACBrLib ausente; consulta CNPJ via HTTP (provedor=%s)', provedor,
        )
    return consultar_http(digitos, provedor)


__all__ = [
    'AcbrLibError', 'CAMPOS', 'PROVEDORES', 'consultar', 'consultar_http', 'fmt_cnpj',
    'montar_ficha', 'parse_resposta', 'rotulos_dados', 'split_cnaes',
]
