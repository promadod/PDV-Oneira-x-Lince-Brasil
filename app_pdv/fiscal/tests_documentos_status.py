"""Status efetivo na listagem de documentos (cancelado / inutilizado)."""
from types import SimpleNamespace

from django.test import SimpleTestCase

from app_pdv.fiscal.documentos_service import documento_status_efetivo


class DocumentoStatusEfetivoTests(SimpleTestCase):
    def test_cancelado_nao_vira_autorizado_pelo_payload(self):
        doc = SimpleNamespace(
            status='cancelado',
            chave_acesso='33261249747180000169550020000000151449877670',
            status_sefaz='100',
            payload_retorno={'status': 'autorizado'},
        )
        self.assertEqual(documento_status_efetivo(doc), 'cancelado')

    def test_inutilizado(self):
        doc = SimpleNamespace(
            status='inutilizado',
            chave_acesso='',
            status_sefaz='',
            payload_retorno={'status': 'inutilizado'},
        )
        self.assertEqual(documento_status_efetivo(doc), 'inutilizado')

    def test_autorizado_por_chave_sefaz(self):
        doc = SimpleNamespace(
            status='processando',
            chave_acesso='33261249747180000169550020000000151449877670',
            status_sefaz='100',
            payload_retorno={},
        )
        self.assertEqual(documento_status_efetivo(doc), 'autorizado')
