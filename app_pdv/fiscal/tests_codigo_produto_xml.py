from decimal import Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase

from app_pdv.fiscal.acbr_lib_ini import montar_ini_nfe
from app_pdv.fiscal.models import ProdutoDadosFiscais
from app_pdv.fiscal.produto_fiscal import (
    codigo_ean_para_xml,
    codigo_produto_para_xml,
    montar_item_focus_json,
)
from app_pdv.models import ItemEstoque, Loja, Produto


class _Cfg:
    ambiente = 'homologacao'
    cnpj = '12345678000199'
    codigo_ibge = '3304557'
    uf = 'RJ'
    crt = '1'
    razao_social = 'LOJA TESTE'
    nome_fantasia = 'TESTE'
    inscricao_estadual = '123'
    inscricao_municipal = ''
    cnae = ''
    logradouro = 'Rua A'
    numero = '10'
    complemento = ''
    bairro = 'Centro'
    cep = '20040020'
    municipio = 'Rio de Janeiro'
    telefone = '21999999999'
    csc_id = '1'
    csc_token = 'abc'


class CodigoProdutoXmlHelpersTest(SimpleTestCase):
    def test_usa_barras_quando_configurado(self):
        p = SimpleNamespace(pk=3726, codigo_barras='7891234567890')
        self.assertEqual(codigo_produto_para_xml(p), '7891234567890')
        self.assertEqual(codigo_ean_para_xml(p), '7891234567890')

    def test_sem_barras_usa_id_interno(self):
        p = SimpleNamespace(pk=3726, codigo_barras='')
        self.assertEqual(codigo_produto_para_xml(p), '3726')
        self.assertEqual(codigo_ean_para_xml(p), 'SEM GTIN')

    def test_barras_nao_gtin_vai_no_cprod_mas_sem_ean(self):
        p = SimpleNamespace(pk=10, codigo_barras='ABC-99')
        self.assertEqual(codigo_produto_para_xml(p), 'ABC-99')
        self.assertEqual(codigo_ean_para_xml(p), 'SEM GTIN')

    def test_ini_cprod_e_cean_com_barras(self):
        payload = {
            'natureza_operacao': 'VENDA',
            'items': [{
                'codigo_produto': '7891000100103',
                'codigo_ean': '7891000100103',
                'descricao': 'PROD',
                'codigo_ncm': '18069000',
                'cfop': '5102',
                'quantidade_comercial': 1,
                'valor_unitario_comercial': 10,
                'valor_bruto': 10,
                'icms_origem': '0',
                'icms_situacao_tributaria': '102',
                'pis_situacao_tributaria': '49',
                'cofins_situacao_tributaria': '49',
            }],
            'formas_pagamento': [{'forma_pagamento': '01', 'valor_pagamento': 10}],
        }
        ini = montar_ini_nfe(_Cfg(), payload, tipo='nfce', numero=1, serie=1)
        self.assertIn('cProd=7891000100103', ini)
        self.assertIn('cEAN=7891000100103', ini)
        self.assertIn('cEANTrib=7891000100103', ini)

    def test_ini_sem_barras_usa_codigo_interno(self):
        payload = {
            'natureza_operacao': 'VENDA',
            'items': [{
                'codigo_produto': '3726',
                'codigo_ean': 'SEM GTIN',
                'descricao': 'PROD',
                'codigo_ncm': '18069000',
                'cfop': '5102',
                'quantidade_comercial': 1,
                'valor_unitario_comercial': 10,
                'valor_bruto': 10,
                'icms_origem': '0',
                'icms_situacao_tributaria': '102',
                'pis_situacao_tributaria': '49',
                'cofins_situacao_tributaria': '49',
            }],
            'formas_pagamento': [{'forma_pagamento': '01', 'valor_pagamento': 10}],
        }
        ini = montar_ini_nfe(_Cfg(), payload, tipo='nfce', numero=1, serie=1)
        self.assertIn('cProd=3726', ini)
        self.assertIn('cEAN=SEM GTIN', ini)


class CodigoProdutoXmlIntegracaoTest(TestCase):
    def setUp(self):
        self.loja = Loja.objects.create(nome='loja-cod-xml')
        item = ItemEstoque.objects.create(loja=self.loja, nome='Item', unidade_medida='UN')
        self.prod_barras = Produto.objects.create(
            loja=self.loja, item_estoque=item, nome_venda='Com barras',
            codigo_barras='7891000100103', preco_venda=Decimal('10'), ativo=True,
        )
        self.prod_sem = Produto.objects.create(
            loja=self.loja, nome_venda='Sem barras',
            codigo_barras='', preco_venda=Decimal('5'), ativo=True,
        )
        for p in (self.prod_barras, self.prod_sem):
            ProdutoDadosFiscais.objects.create(
                produto=p, ncm='18069000', cfop_venda='5102', csosn='102',
            )

    def test_montar_item_com_barras(self):
        item = montar_item_focus_json(self.loja, self.prod_barras, quantidade=1, preco_unitario=10)
        self.assertEqual(item['codigo_produto'], '7891000100103')
        self.assertEqual(item['produto_id'], str(self.prod_barras.pk))
        self.assertEqual(item['codigo_ean'], '7891000100103')

    def test_montar_item_sem_barras(self):
        item = montar_item_focus_json(self.loja, self.prod_sem, quantidade=1, preco_unitario=5)
        self.assertEqual(item['codigo_produto'], str(self.prod_sem.pk))
        self.assertEqual(item['codigo_ean'], 'SEM GTIN')
