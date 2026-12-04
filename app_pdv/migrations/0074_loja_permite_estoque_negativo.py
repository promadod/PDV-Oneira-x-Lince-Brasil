from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('app_pdv', '0073_loja_segmento_piloto'),
    ]

    operations = [
        migrations.AddField(
            model_name='loja',
            name='permite_estoque_negativo',
            field=models.BooleanField(
                default=False,
                help_text=(
                    'Ativo: permite vender sem estoque disponível (estoque pode ficar negativo). '
                    'Use em lojas que não fazem controle de estoque.'
                ),
                verbose_name='Permitir venda com estoque negativo?',
            ),
        ),
    ]
