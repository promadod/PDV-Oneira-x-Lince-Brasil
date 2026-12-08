from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('app_pdv', '0074_loja_permite_estoque_negativo'),
    ]

    operations = [
        migrations.AlterField(
            model_name='fiscalconfig',
            name='provedor_emissao',
            field=models.CharField(
                choices=[
                    ('api', 'ACBr API (OAuth HTTP)'),
                    ('lib', 'ACBrLib Pro (SEFAZ direto)'),
                ],
                default='lib',
                help_text=(
                    'Padrão: ACBrLib Pro (SEFAZ direto com certificado A1). '
                    'API = OAuth HTTP (créditos ACBr).'
                ),
                max_length=10,
                verbose_name='Provedor de emissão',
            ),
        ),
    ]
