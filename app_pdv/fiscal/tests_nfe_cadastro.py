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
    importar_cadastros_nfe_da_piloto,
    pesos_botijao,
    tipo_botijao_do_texto,
)
from app_pdv.models import Loja, Produto


class PesosBotijaoTests(TestCase):
    def test_detecta_p13_p20_p45(self):
        self.assertEqual(tipo_botijao_do_texto('Gás P13'), '13')
        self.assertEqual(tipo_botijao_do_texto('GLP P20 CHEIO'), '20')
        self.assertEqual(tipo_botijao_do_texto('P45'), '45')

    def test_pesos_p13_14_unidades(self):
        liquido, bruto = pesos_botijao(14, '13')
        self.assertEqual(liquido, Decimal('182.000'))
        self.assertEqual(bruto, Decimal('392.000'))

    def test_pesos_p20_e_p45(self):
        self.assertEqual(pesos_botijao(1, '20'), (Decimal('20.000'), Decimal('39.000')))
        self.assertEqual(pesos_botijao(1, '45'), (Decimal('45.000'), Decimal('81.000')))

    def test_calcular_pesos_itens(self):
        loja = Loja.objects.create(nome='Loja Peso')
        prod = Produto.objects.create(loja=loja, nome_venda='Gás P13', preco_venda=Decimal('90'))
        out = calcular_pesos_itens_nfe([{'produto': prod, 'quantidade': 14}])
        self.assertTrue(out['detectou_botijao'])
        self.assertEqual(out['quantidade_volumes'], 14)
        self.assertEqual(out['peso_liquido'], Decimal('182.000'))
        self.assertEqual(out['peso_bruto'], Decimal('392.000'))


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
