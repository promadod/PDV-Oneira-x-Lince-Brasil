from decimal import Decimal

from django.test import TestCase

from app_pdv.fiscal.models import (
    NaturezaOperacaoFiscal,
    NfeCadastroDestinatario,
    NfeCadastroTotais,
    NfeCadastroTransportador,
    NfeCadastroVolumes,
)
from app_pdv.fiscal.nfe_cadastro import (
    calcular_pesos_itens_nfe,
    classificar_peso_produto,
    importar_cadastros_nfe_da_piloto,
    listar_cadastros,
    pesos_botijao,
    tipo_botijao_do_texto,
)
from app_pdv.models import Loja, Produto


class PesosBotijaoTests(TestCase):
    def test_detecta_p13_p20_p45(self):
        self.assertEqual(tipo_botijao_do_texto('Gás P13'), '13')
        self.assertEqual(tipo_botijao_do_texto('GLP P20 CHEIO'), '20')
        self.assertEqual(tipo_botijao_do_texto('P45'), '45')

    def test_pesos_p13_cheio(self):
        liquido, bruto = pesos_botijao(2, '13')
        self.assertEqual(liquido, Decimal('28.000'))  # 2 × 14
        self.assertEqual(bruto, Decimal('56.000'))  # 2 × 28

    def test_pesos_p20_e_p45(self):
        self.assertEqual(pesos_botijao(1, '20'), (Decimal('25.000'), Decimal('46.000')))
        self.assertEqual(pesos_botijao(1, '45'), (Decimal('52.000'), Decimal('98.000')))

    def test_vasilhame_mesmo_peso(self):
        loja = Loja.objects.create(nome='Loja Gas', segmento='revenda_gas')
        prod = Produto.objects.create(loja=loja, nome_venda='VASILHAME DE 13 KG', preco_venda=Decimal('10'))
        info = classificar_peso_produto(prod)
        self.assertEqual(info['especie'], 'vasilhame')
        self.assertEqual(info['liquido_un'], Decimal('14'))
        self.assertEqual(info['bruto_un'], Decimal('14'))
        out = calcular_pesos_itens_nfe([{'produto': prod, 'quantidade': 3}])
        self.assertEqual(out['peso_liquido'], Decimal('42.000'))
        self.assertEqual(out['peso_bruto'], Decimal('42.000'))

    def test_galao_agua(self):
        loja = Loja.objects.create(nome='Loja Agua')
        prod = Produto.objects.create(loja=loja, nome_venda='GALÃO DE ÁGUA 20L', preco_venda=Decimal('15'))
        info = classificar_peso_produto(prod)
        self.assertEqual(info['especie'], 'galao')
        out = calcular_pesos_itens_nfe([{'produto': prod, 'quantidade': 1}])
        self.assertEqual(out['peso_bruto'], Decimal('21.000'))

    def test_calcular_pesos_itens_cheio(self):
        loja = Loja.objects.create(nome='Loja Peso')
        prod = Produto.objects.create(loja=loja, nome_venda='Gás P13', preco_venda=Decimal('90'))
        out = calcular_pesos_itens_nfe([{'produto': prod, 'quantidade': 14}])
        self.assertTrue(out['detectou_botijao'])
        self.assertEqual(out['quantidade_volumes'], 14)
        self.assertEqual(out['peso_liquido'], Decimal('196.000'))  # 14×14
        self.assertEqual(out['peso_bruto'], Decimal('392.000'))  # 14×28


class ImportarCadastrosNfePilotoTests(TestCase):
    def setUp(self):
        self.piloto = Loja.objects.create(nome='Piloto Gas', segmento='revenda_gas', loja_piloto=True)
        self.destino = Loja.objects.create(nome='Nova Gas', segmento='revenda_gas')
        from app_pdv.fiscal.services import get_or_create_config

        cfg = get_or_create_config(self.piloto)
        cfg.cnpj = '55434916000141'
        cfg.razao_social = 'FZ DISTRIBUIDORA LTDA'
        cfg.save()
        cfg_d = get_or_create_config(self.destino)
        cfg_d.cnpj = '12345678000199'
        cfg_d.razao_social = 'NOVA GAS LTDA'
        cfg_d.save()

        NfeCadastroDestinatario.objects.create(
            loja=self.piloto,
            apelido='Supergas',
            nome='SUPERGASBRAS ENERGIA LTDA',
            cnpj='19791896009906',
            municipio='DUQUE DE CAXIAS',
            uf='RJ',
        )
        NfeCadastroTransportador.objects.create(
            loja=self.piloto,
            apelido='Própria',
            nome='FZ DISTRIBUIDORA LTDA',
            cnpj='55434916000141',
            eh_emitente=True,
            modalidade_frete='0',
        )
        NfeCadastroVolumes.objects.create(
            loja=self.piloto, apelido='GLP', especie='GLP', marca='SUPER',
        )
        NfeCadastroTotais.objects.create(loja=self.piloto, apelido='Padrão', valor_ipi=0)
        NaturezaOperacaoFiscal.objects.create(
            loja=self.piloto, cfop='5667', descricao='OUTRA SAIDA', tributacao='cst_61_combustivel',
        )

    def test_copia_presets_e_regenera_emitente(self):
        stats = importar_cadastros_nfe_da_piloto(self.destino, self.piloto)
        self.assertEqual(stats['destinatarios'], 1)
        self.assertEqual(stats['volumes'], 1)
        self.assertEqual(stats['totais'], 1)
        self.assertEqual(stats['naturezas'], 1)
        self.assertEqual(stats['transportadores'], 1)
        dest = NfeCadastroDestinatario.objects.get(loja=self.destino)
        self.assertEqual(dest.nome, 'SUPERGASBRAS ENERGIA LTDA')
        tr = NfeCadastroTransportador.objects.get(loja=self.destino)
        self.assertTrue(tr.eh_emitente)
        self.assertIn('12345678000199', tr.cnpj)
        self.assertEqual(tr.nome, 'NOVA GAS LTDA')

    def test_transportador_lista_inclui_destinatarios(self):
        NfeCadastroDestinatario.objects.create(
            loja=self.destino, apelido='Cliente X', nome='CLIENTE X LTDA', cnpj='11222333000144',
        )
        itens = listar_cadastros(self.destino, 'transportador')
        rotulos = [i['rotulo'] for i in itens]
        self.assertTrue(any('destinatário' in (r or '').lower() for r in rotulos))
