"""Cancelamento / CC-e via ACBrLib (sem Focus)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from app_pdv.fiscal.acbr_lib_retorno import retorno_cancelamento_lib, retorno_carta_correcao_lib
from app_pdv.fiscal.focus_client import FocusNFeError
from app_pdv.fiscal.services import cancelar_documento, carta_correcao_documento


class RetornoCancelamentoLibTests(SimpleTestCase):
    def test_cstat_101_ok(self):
        out = retorno_cancelamento_lib({
            'ok': True,
            'resposta': {'cStat': '101', 'xMotivo': 'Cancelamento de NF-e homologado', 'nProt': '123'},
        })
        self.assertTrue(out['ok'])
        self.assertEqual(out['status'], 'cancelado')
        self.assertEqual(out['status_sefaz'], '101')

    def test_cstat_rejeicao(self):
        out = retorno_cancelamento_lib({
            'ok': True,
            'resposta': {'cStat': '580', 'xMotivo': 'Rejeicao: prazo'},
        })
        self.assertFalse(out['ok'])
        self.assertEqual(out['status'], 'erro')

    def test_cce_135(self):
        out = retorno_carta_correcao_lib({
            'ok': True,
            'resposta': {'cStat': '135', 'xMotivo': 'Evento registrado'},
        })
        self.assertTrue(out['ok'])


class CancelarDocumentoLibTests(SimpleTestCase):
    def _doc(self, **kwargs):
        base = dict(
            id=244,
            tipo='nfe',
            status='autorizado',
            chave_acesso='33261249747180000169550020000000151449877670',
            ref='nfe-244',
            loja=SimpleNamespace(id=1),
            protocolo='233260611524129',
            status_sefaz='100',
            mensagem_sefaz='',
            payload_retorno={},
        )
        base.update(kwargs)
        doc = SimpleNamespace(**base)
        doc.save = MagicMock()
        return doc

    def _cfg(self):
        return SimpleNamespace(
            cnpj='49.747.180/0001-69',
            acbr_lib_pfx_path='fiscal/certs/1/certificado.pfx',
            acbr_lib_pfx_senha='x',
            uf='RJ',
            ambiente='producao',
            csc_id='',
            csc_token='',
            contingencia_ativa=False,
            provedor_emissao='lib',
        )

    @patch('app_pdv.fiscal.services.DocumentoFiscalEvento.objects.create')
    @patch('app_pdv.fiscal.services.get_or_create_config')
    @patch('app_pdv.fiscal.acbr_lib_client.AcbrLibClient.cancelar')
    @patch('app_pdv.fiscal.acbr_lib_client.acbr_lib_habilitada', return_value=True)
    def test_cancelar_usa_lib_sem_focus(self, _hab, mock_cancelar, mock_cfg, _evt):
        mock_cfg.return_value = self._cfg()
        mock_cancelar.return_value = {
            'ok': True,
            'resposta': {'cStat': '101', 'xMotivo': 'Cancelamento de NF-e homologado'},
        }
        doc = self._doc()
        out = cancelar_documento(doc, 'Erro de digitação no valor da nota')
        self.assertEqual(out.status, 'cancelado')
        mock_cancelar.assert_called_once()
        args, kwargs = mock_cancelar.call_args
        self.assertEqual(kwargs['chave'], doc.chave_acesso)
        self.assertEqual(kwargs['cnpj'], '49747180000169')

    @patch('app_pdv.fiscal.services.get_or_create_config')
    @patch('app_pdv.fiscal.acbr_lib_client.acbr_lib_habilitada', return_value=True)
    def test_cancelar_sem_chave_falha(self, _hab, mock_cfg):
        mock_cfg.return_value = self._cfg()
        doc = self._doc(chave_acesso='')
        with self.assertRaises(FocusNFeError) as ctx:
            cancelar_documento(doc, 'Justificativa com mais de quinze')
        self.assertIn('chave', str(ctx.exception).lower())

    @patch('app_pdv.fiscal.services.DocumentoFiscalEvento.objects.create')
    @patch('app_pdv.fiscal.services.DocumentoFiscalEvento.objects.filter')
    @patch('app_pdv.fiscal.services.get_or_create_config')
    @patch('app_pdv.fiscal.acbr_lib_client.AcbrLibClient.carta_correcao')
    @patch('app_pdv.fiscal.acbr_lib_client.acbr_lib_habilitada', return_value=True)
    def test_cce_usa_lib(self, _hab, mock_cce, mock_cfg, mock_filter, _evt):
        mock_cfg.return_value = self._cfg()
        mock_filter.return_value.count.return_value = 0
        mock_cce.return_value = {
            'ok': True,
            'resposta': {'cStat': '135', 'xMotivo': 'Evento registrado e vinculado a NF-e'},
        }
        doc = self._doc()
        carta_correcao_documento(doc, 'Corrigindo endereco do destinatario X')
        mock_cce.assert_called_once()
        self.assertEqual(doc.carta_correcao, 'Corrigindo endereco do destinatario X')
