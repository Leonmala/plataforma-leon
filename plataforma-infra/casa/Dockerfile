# Imagem da CASA dos agentes (peça 3): Hermes (2º gateway) + pacote casa_agentes. Serve dois serviços do compose:
#   hermes-operadores -> `python -m casa_agentes gateway`  (executa `hermes gateway run` com o home da casa)
#   casa-gestor       -> `python -m casa_agentes gestor`   (git -> validar -> broker -> aplicar -> fumaça -> status)
# Contexto de build: plataforma-infra/ (ver .dockerignore: só este arquivo e src/casa_agentes/ entram).
#
# Base: nousresearch/hermes-agent:latest, fixada pelo digest do ÍNDICE multi-arquitetura (obtido no Docker Hub em
# 2026-12-29). Atualizar a base = trocar este digest em PR (o validador embutido aqui vale até a próxima imagem:
# o gestor nunca executa o validador do main puxado).
FROM nousresearch/hermes-agent@sha256:9f8dd7b15c93167a77a9fc0b72eca822d1ff35c322f5cdd0381c3bb18ca3d312

USER root
# Instalação do pacote: cópia somente leitura numa pasta fora de qualquer clone, exposta pelo PYTHONPATH (o interpretador
# do Hermes já traz o PyYAML). Sem pip: o ambiente do Hermes é selado.
COPY src/casa_agentes /opt/casa/lib/casa_agentes
# Volumes novos herdam dono e modo destas pastas: o uid 10006 (hermes-operadores e casa-gestor) escreve; mais ninguém lê.
RUN chmod -R a+rX,go-w /opt/casa \
    && mkdir -p /casa /dados \
    && chown 10006:10006 /casa /dados \
    && chmod 0700 /casa /dados

ENV PYTHONPATH=/opt/casa/lib \
    CASA_DIR=/casa
USER 10006:10006
# Sem o init (s6) da base: o compose roda com `init: true`, uid fixo e raiz somente leitura.
ENTRYPOINT ["python", "-m", "casa_agentes"]
CMD ["gateway"]
