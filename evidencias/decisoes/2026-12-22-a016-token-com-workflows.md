# A0.16 "a Marina não consegue mudar o CI" - DECISAO-LEON (risco aceito)

Data: 2026-12-22. Canal: chat com a Marina. Registrado no repositório em 2026-12-23.

Decisão: o Leon não opera o GitHub (só chat). A troca do token da Marina por um sem permissão Workflows foi abandonada.
Risco aceito: o token da Marina pode alterar .github/workflows e plataforma-infra/portoes/.
Mitigação em vigor: o CI avisa (::warning::) todo PR que mexe em portões/CI, e esses PRs passam por revisão G10
cross-vendor (Gemini + DeepSeek) antes do merge. Lint/tipos/testes usam os portões do commit BASE (git archive).
