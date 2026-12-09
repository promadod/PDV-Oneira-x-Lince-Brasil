"""Cadastros reutilizáveis de NF-e + pesos de botijão / vasilhame / galão."""
from __future__ import annotations

import re
from decimal import Decimal

from django.db import transaction

from .models import (
    NaturezaOperacaoFiscal,
    NfeCadastroDestinatario,
    NfeCadastroTotais,
    NfeCadastroTransportador,
    NfeCadastroVolumes,
)
from .produto_fiscal import _RE_BOTIJAO_P, _peso_kg_do_rotulo

# Gás cheio: peso bruto por unidade (kg). Líquido = bruto − vasilhame vazio.
PESO_BRUTO_CHEIO = {
    '13': Decimal('28'),
    '20': Decimal('46'),
    '45': Decimal('98'),
}
# Vasilhame vazio: bruto = líquido (mesmo valor).
PESO_VASILHAME = {
    '13': Decimal('14'),
    '20': Decimal('21'),
    '45': Decimal('46'),
    'agua': Decimal('1'),
}
PESO_GALAQ_AGUA = Decimal('21')

_RE_VASILHAME = re.compile(r'^\s*VASILHAME\b', re.I)
_RE_VASILHAME_AGUA = re.compile(r'VASILHAME.*(?:AGUA|ÁGUA)', re.I)
_RE_GALAQ = re.compile(
    r'(?:GAL[AÃ]O|GALAO).{0,20}(?:AGUA|ÁGUA)|(?:AGUA|ÁGUA).{0,20}(?:20\s*L|20L)',
    re.I,
)


def _q(valor: Decimal | float | int | str) -> Decimal:
    return Decimal(str(valor)).quantize(Decimal('0.001'))


def tipo_botijao_do_texto(texto: str) -> str | None:
    """Retorna '13' | '20' | '45' se reconhecer P13/P20/P45 (ou kg equivalente)."""
    t = (texto or '').strip()
    if not t:
        return None
    m = _RE_BOTIJAO_P.search(t)
    if m:
        digitos = str(int(m.group(1)))
        if digitos in PESO_BRUTO_CHEIO:
            return digitos
    kg = _peso_kg_do_rotulo(t)
    if kg in (13.0, 20.0, 45.0):
        return str(int(kg))
    return None


def classificar_peso_produto(produto) -> dict | None:
    """
    Classifica produto para cálculo de volumes.
    Retorna dict: especie ('cheio'|'vasilhame'|'galao'), tipo, liquido_un, bruto_un
    ou None se não reconhecer.
    """
    textos = []
    for attr in ('nome_venda', 'nome', 'codigo', 'codigo_barras'):
        val = str(getattr(produto, attr, None) or '').strip()
        if val:
            textos.append(val)
    if not textos:
        return None
    principal = textos[0]
    juntado = ' '.join(textos)

    if _RE_VASILHAME.search(principal) or _RE_VASILHAME.search(juntado):
        if _RE_VASILHAME_AGUA.search(juntado):
            p = PESO_VASILHAME['agua']
            return {
                'especie': 'vasilhame',
                'tipo': 'agua',
                'liquido_un': p,
                'bruto_un': p,
            }
        tipo = tipo_botijao_do_texto(juntado)
        if tipo and tipo in PESO_VASILHAME:
            p = PESO_VASILHAME[tipo]
            return {
                'especie': 'vasilhame',
                'tipo': tipo,
                'liquido_un': p,
                'bruto_un': p,
            }
        # Fallback: "VASILHAME DE 13 KG" sem P13 explícito
        m = re.search(r'(\d+)\s*KG', juntado, re.I)
        if m:
            tipo = str(int(m.group(1)))
            if tipo in PESO_VASILHAME:
                p = PESO_VASILHAME[tipo]
                return {
                    'especie': 'vasilhame',
                    'tipo': tipo,
                    'liquido_un': p,
                    'bruto_un': p,
                }
        return None

    if _RE_GALAQ.search(juntado):
        return {
            'especie': 'galao',
            'tipo': 'agua20',
            'liquido_un': PESO_GALAQ_AGUA,
            'bruto_un': PESO_GALAQ_AGUA,
        }

    tipo = tipo_botijao_do_texto(juntado)
    if tipo and tipo in PESO_BRUTO_CHEIO:
        bruto = PESO_BRUTO_CHEIO[tipo]
        vazio = PESO_VASILHAME.get(tipo, Decimal('0'))
        liquido = bruto - vazio  # P13: 28-14=14; P20: 25; P45: 52
        if liquido <= 0:
            liquido = bruto
        return {
            'especie': 'cheio',
            'tipo': tipo,
            'liquido_un': liquido,
            'bruto_un': bruto,
        }
    return None


def tipo_botijao_do_produto(produto) -> str | None:
    info = classificar_peso_produto(produto)
    if not info:
        return None
    if info['especie'] == 'galao':
        return 'galao'
    if info['especie'] == 'vasilhame':
        return f"vazio_{info['tipo']}"
    return info['tipo']


def pesos_botijao(quantidade: float | Decimal, tipo: str) -> tuple[Decimal, Decimal]:
    """Compat: (liquido, bruto) para gás cheio P13/P20/P45."""
    tipo = str(tipo or '').strip()
    if tipo not in PESO_BRUTO_CHEIO:
        return Decimal('0'), Decimal('0')
    qtd = Decimal(str(quantidade or 0))
    if qtd <= 0:
        return Decimal('0'), Decimal('0')
    bruto_un = PESO_BRUTO_CHEIO[tipo]
    liquido_un = bruto_un - PESO_VASILHAME.get(tipo, Decimal('0'))
    if liquido_un <= 0:
        liquido_un = bruto_un
    return _q(qtd * liquido_un), _q(qtd * bruto_un)


def pesos_da_classificacao(quantidade: float | Decimal, info: dict) -> tuple[Decimal, Decimal]:
    qtd = Decimal(str(quantidade or 0))
    if qtd <= 0:
        return Decimal('0'), Decimal('0')
    return _q(qtd * info['liquido_un']), _q(qtd * info['bruto_un'])


def calcular_pesos_itens_nfe(itens: list, *, loja=None) -> dict:
    """
    Soma pesos automáticos (P13/P20/P45 cheio, vasilhame, galão).
    Em lojas que não são revenda_gas, só calcula se o nome do produto for reconhecido
    (mesma regra — produtos de gás em outras lojas também funcionam).
    """
    qtd_vols = 0
    liquido = Decimal('0')
    bruto = Decimal('0')
    for linha in itens or []:
        produto = linha.get('produto')
        if not produto:
            continue
        info = classificar_peso_produto(produto)
        if not info:
            continue
        qtd = Decimal(str(linha.get('quantidade') or 0))
        if qtd <= 0:
            continue
        liq, bru = pesos_da_classificacao(qtd, info)
        liquido += liq
        bruto += bru
        qtd_vols += int(round(float(qtd))) or 0
    return {
        'quantidade_volumes': max(qtd_vols, 0),
        'peso_liquido': liquido,
        'peso_bruto': bruto,
        'detectou_botijao': liquido > 0 or bruto > 0,
    }


def _digits(valor: str) -> str:
    return ''.join(c for c in str(valor or '') if c.isdigit())


def transportador_da_loja(loja, *, apelido: str = 'Própria loja') -> dict:
    """Monta dict de transportador a partir do FiscalConfig da loja."""
    from .services import get_or_create_config

    cfg = get_or_create_config(loja)
    ender = ' '.join(
        p for p in [
            (cfg.logradouro or '').strip(),
            (cfg.numero or '').strip(),
        ] if p
    )
    return {
        'apelido': apelido,
        'nome': (cfg.razao_social or cfg.nome_fantasia or loja.nome or '')[:120],
        'cnpj': _digits(cfg.cnpj or getattr(loja, 'cnpj', '')),
        'cpf': '',
        'inscricao_estadual': (cfg.inscricao_estadual or '').strip(),
        'endereco': ender[:200],
        'municipio': (cfg.municipio or '')[:100],
        'uf': (cfg.uf or '')[:2].upper(),
        'placa': '',
        'uf_veiculo': (cfg.uf or '')[:2].upper(),
        'codigo_antt': '',
        'modalidade_frete': '0',
        'eh_emitente': True,
    }


def destinatario_to_dict(obj: NfeCadastroDestinatario) -> dict:
    return {
        'id': obj.id,
        'apelido': obj.apelido,
        'nome': obj.nome,
        'nome_destinatario': obj.nome,
        'cnpj': obj.cnpj,
        'cnpj_destinatario': obj.cnpj,
        'cpf': obj.cpf,
        'cpf_destinatario': obj.cpf,
        'indicador_ie': obj.indicador_ie,
        'indicador_ie_destinatario': obj.indicador_ie,
        'inscricao_estadual': obj.inscricao_estadual,
        'inscricao_estadual_destinatario': obj.inscricao_estadual,
        'cep': obj.cep,
        'logradouro': obj.logradouro,
        'numero': obj.numero,
        'complemento': obj.complemento,
        'bairro': obj.bairro,
        'municipio': obj.municipio,
        'uf': obj.uf,
        'codigo_municipio': obj.codigo_municipio,
        'telefone': obj.telefone,
        'rotulo': obj.apelido or obj.nome,
    }


def destinatario_como_transportador_dict(obj: NfeCadastroDestinatario) -> dict:
    """Converte destinatário fiscal em payload de transportador (importação no caminhão)."""
    ender = ' '.join(
        p for p in [
            (obj.logradouro or '').strip(),
            (obj.numero or '').strip(),
            (obj.complemento or '').strip(),
        ] if p
    )
    return {
        'id': f'dest-{obj.id}',
        'origem': 'destinatario',
        'apelido': obj.apelido or obj.nome,
        'nome': obj.nome,
        'transportador_nome': obj.nome,
        'cnpj': obj.cnpj,
        'transportador_cnpj': obj.cnpj,
        'cpf': obj.cpf,
        'transportador_cpf': obj.cpf,
        'inscricao_estadual': obj.inscricao_estadual,
        'transportador_ie': obj.inscricao_estadual,
        'endereco': ender[:200],
        'transportador_endereco': ender[:200],
        'municipio': obj.municipio,
        'transportador_municipio': obj.municipio,
        'uf': obj.uf,
        'transportador_uf': obj.uf,
        'placa': '',
        'placa_veiculo': '',
        'uf_veiculo': (obj.uf or '')[:2],
        'codigo_antt': '',
        'modalidade_frete': '0',
        'eh_emitente': False,
        'rotulo': f'{obj.apelido or obj.nome} (destinatário)',
    }


def transportador_to_dict(obj: NfeCadastroTransportador) -> dict:
    return {
        'id': obj.id,
        'origem': 'transportador',
        'apelido': obj.apelido,
        'nome': obj.nome,
        'transportador_nome': obj.nome,
        'cnpj': obj.cnpj,
        'transportador_cnpj': obj.cnpj,
        'cpf': obj.cpf,
        'transportador_cpf': obj.cpf,
        'inscricao_estadual': obj.inscricao_estadual,
        'transportador_ie': obj.inscricao_estadual,
        'endereco': obj.endereco,
        'transportador_endereco': obj.endereco,
        'municipio': obj.municipio,
        'transportador_municipio': obj.municipio,
        'uf': obj.uf,
        'transportador_uf': obj.uf,
        'placa': obj.placa,
        'placa_veiculo': obj.placa,
        'uf_veiculo': obj.uf_veiculo,
        'codigo_antt': obj.codigo_antt,
        'modalidade_frete': obj.modalidade_frete,
        'eh_emitente': obj.eh_emitente,
        'rotulo': obj.apelido or obj.nome or f'#{obj.id}',
    }


def volumes_to_dict(obj: NfeCadastroVolumes) -> dict:
    return {
        'id': obj.id,
        'apelido': obj.apelido,
        'quantidade': obj.quantidade,
        'quantidade_volumes': obj.quantidade,
        'especie': obj.especie,
        'especie_volumes': obj.especie,
        'marca': obj.marca,
        'marca_volumes': obj.marca,
        'numeracao': obj.numeracao,
        'numeracao_volumes': obj.numeracao,
        'rotulo': obj.apelido or obj.especie or f'#{obj.id}',
    }


def totais_to_dict(obj: NfeCadastroTotais) -> dict:
    return {
        'id': obj.id,
        'apelido': obj.apelido,
        'valor_ipi': float(obj.valor_ipi or 0),
        'valor_frete': float(obj.valor_frete or 0),
        'valor_seguro': float(obj.valor_seguro or 0),
        'valor_desconto': float(obj.valor_desconto or 0),
        'valor_outras_despesas': float(obj.valor_outras_despesas or 0),
        'rotulo': obj.apelido or f'Totais #{obj.id}',
    }


def listar_cadastros(loja, tipo: str) -> list[dict]:
    tipo = (tipo or '').strip().lower()
    if tipo == 'destinatario':
        return [destinatario_to_dict(o) for o in NfeCadastroDestinatario.objects.filter(loja=loja)]
    if tipo == 'transportador':
        itens = [transportador_to_dict(o) for o in NfeCadastroTransportador.objects.filter(loja=loja)]
        # Destinatários também podem ser escolhidos como transportador.
        for dest in NfeCadastroDestinatario.objects.filter(loja=loja):
            itens.append(destinatario_como_transportador_dict(dest))
        return itens
    if tipo == 'volumes':
        return [volumes_to_dict(o) for o in NfeCadastroVolumes.objects.filter(loja=loja)]
    if tipo == 'totais':
        return [totais_to_dict(o) for o in NfeCadastroTotais.objects.filter(loja=loja)]
    if tipo == 'natureza':
        from .natureza_service import ensure_naturezas_padrao_loja

        ensure_naturezas_padrao_loja(loja)
        return [
            {
                'id': o.id,
                'cfop': o.cfop,
                'descricao': o.descricao,
                'tributacao': o.tributacao,
                'rotulo': f'{o.cfop} — {o.descricao}',
            }
            for o in NaturezaOperacaoFiscal.objects.filter(loja=loja, ativa=True).order_by('cfop', 'descricao')
        ]
    return []


@transaction.atomic
def importar_cadastros_nfe_da_piloto(destino, origem) -> dict:
    """
    Copia presets NF-e da piloto (não pessoais).
    Transportador eh_emitente ou com CNPJ da piloto → regenera com dados da loja destino.
    """
    from .services import get_or_create_config

    stats = {
        'destinatarios': 0,
        'transportadores': 0,
        'volumes': 0,
        'totais': 0,
        'naturezas': 0,
    }
    if not destino or not origem or destino.pk == origem.pk:
        return stats

    cfg_origem = get_or_create_config(origem)
    cnpj_piloto = _digits(cfg_origem.cnpj or getattr(origem, 'cnpj', ''))

    for src in NfeCadastroDestinatario.objects.filter(loja=origem):
        exists = NfeCadastroDestinatario.objects.filter(
            loja=destino, nome=src.nome, cnpj=src.cnpj, cpf=src.cpf,
        ).exists()
        if exists:
            continue
        NfeCadastroDestinatario.objects.create(
            loja=destino,
            apelido=src.apelido,
            nome=src.nome,
            cnpj=src.cnpj,
            cpf=src.cpf,
            indicador_ie=src.indicador_ie,
            inscricao_estadual=src.inscricao_estadual,
            cep=src.cep,
            logradouro=src.logradouro,
            numero=src.numero,
            complemento=src.complemento,
            bairro=src.bairro,
            municipio=src.municipio,
            uf=src.uf,
            codigo_municipio=src.codigo_municipio,
            telefone=src.telefone,
        )
        stats['destinatarios'] += 1

    for src in NfeCadastroTransportador.objects.filter(loja=origem):
        cnpj_src = _digits(src.cnpj)
        regenerar = src.eh_emitente or (cnpj_piloto and cnpj_src == cnpj_piloto)
        if regenerar:
            dados = transportador_da_loja(destino, apelido=src.apelido or 'Própria loja')
            if NfeCadastroTransportador.objects.filter(loja=destino, eh_emitente=True).exists():
                continue
            NfeCadastroTransportador.objects.create(loja=destino, **dados)
        else:
            if NfeCadastroTransportador.objects.filter(loja=destino, nome=src.nome, cnpj=src.cnpj).exists():
                continue
            NfeCadastroTransportador.objects.create(
                loja=destino,
                apelido=src.apelido,
                nome=src.nome,
                cnpj=src.cnpj,
                cpf=src.cpf,
                inscricao_estadual=src.inscricao_estadual,
                endereco=src.endereco,
                municipio=src.municipio,
                uf=src.uf,
                placa='',
                uf_veiculo=src.uf_veiculo,
                codigo_antt='',
                modalidade_frete=src.modalidade_frete or '0',
                eh_emitente=False,
            )
        stats['transportadores'] += 1

    for src in NfeCadastroVolumes.objects.filter(loja=origem):
        if NfeCadastroVolumes.objects.filter(loja=destino, especie=src.especie, marca=src.marca, apelido=src.apelido).exists():
            continue
        NfeCadastroVolumes.objects.create(
            loja=destino,
            apelido=src.apelido,
            quantidade=src.quantidade,
            especie=src.especie,
            marca=src.marca,
            numeracao=src.numeracao,
        )
        stats['volumes'] += 1

    for src in NfeCadastroTotais.objects.filter(loja=origem):
        if NfeCadastroTotais.objects.filter(loja=destino, apelido=src.apelido).exists():
            continue
        NfeCadastroTotais.objects.create(
            loja=destino,
            apelido=src.apelido or 'Padrão',
            valor_ipi=src.valor_ipi,
            valor_frete=src.valor_frete,
            valor_seguro=src.valor_seguro,
            valor_desconto=src.valor_desconto,
            valor_outras_despesas=src.valor_outras_despesas,
        )
        stats['totais'] += 1

    for src in NaturezaOperacaoFiscal.objects.filter(loja=origem, ativa=True):
        _, created = NaturezaOperacaoFiscal.objects.get_or_create(
            loja=destino,
            cfop=src.cfop,
            descricao=src.descricao,
            defaults={'tributacao': src.tributacao, 'ativa': True},
        )
        if created:
            stats['naturezas'] += 1

    return stats
