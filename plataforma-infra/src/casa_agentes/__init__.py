"""Casa dos agentes: planta no repositório, validador, aplicador, gestor, status e fumaça.

Fonte única da verdade: tudo que define um agente do 2º Hermes (container da casa) vive no repositório
(`perfis-operadores/`). `validar` confere a planta; `aplicar` escreve os perfis no diretório do Hermes da casa;
o `gestor` faz o laço git -> validar (embutido na imagem) -> políticas no broker -> aplicar -> fumaça -> status.
Só stdlib + PyYAML (a imagem do Hermes já traz o PyYAML). Compatível com Python >= 3.11.
"""
