# Conveniência local (na bancada). O portão de verdade é o CI no GitHub.
.PHONY: check fase

check:
	bash plataforma-infra/portoes/regressao.sh

fase:
	bash plataforma-infra/portoes/portao-fase.sh $(N)
