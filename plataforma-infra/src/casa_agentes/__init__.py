"""Casa dos agentes: planta no repositório (`perfis-operadores/`), validador e aplicador.

Fonte única da verdade: tudo que define um agente do 2º Hermes (container da casa) vive no repositório.
`python -m casa_agentes validar <raiz>` confere a planta; `python -m casa_agentes aplicar ...` escreve os
perfis no diretório do Hermes da casa. Só stdlib + PyYAML (a imagem do Hermes já traz o PyYAML).

Compatível com Python >= 3.11 (o container da casa usa o Python da imagem do Hermes).
"""
