# Pendências de validação

## Windows 11 com WAMP Server e MySQL

- [ ] Executar a aplicação usando `.env.local` derivado de `.env.local.example`, com o MySQL do WAMP ativo e Memcached desativado.
- [ ] Confirmar a migração sobre uma base local existente: anúncios anteriores continuam públicos; novas solicitações ficam pendentes; a coluna de situação da denúncia é criada.
- [ ] Executar a suíte de integração a partir de `Server/` contra a aplicação local e registrar comando, data, versão do MySQL e resultado.
- [ ] Conferir no navegador Windows a fila administrativa, aprovação/negação, mensagens pós-cadastro e os links `tel:`/canais oficiais.
- [ ] Confirmar que o sistema continua funcionando sem Memcached.

Esta verificação ainda não foi executada porque o computador Windows/WAMP não está disponível neste momento. Preencher os resultados quando esse ambiente puder ser acessado; não tratar a validação Docker como substituta.

## Execução Docker

- [x] Executar a suíte em containers Docker com banco de teste isolado.
- [x] Validar a migração de registros legados: solicitações antigas de animais foram mantidas como aprovadas e denúncias antigas receberam a situação padrão `relato_passado`.

**Execução registrada em 25/11/2026:**

- Comando da suíte: `docker compose -p tcc-vqnp-test -f docker-compose.yml -f /tmp/tcc-docker-test/compose.override.yml exec -T server pytest -q test_crud.py` (executado a partir da raiz do projeto).
- Resultado: `25 passed`.
- A migração foi verificada em um banco MariaDB descartável, criado só para esta execução. O banco/volume habitual do projeto não foi usado.
- A verificação Windows 11/WAMP/MySQL permanece pendente e deve ser registrada separadamente quando esse computador estiver disponível.

**Execução anterior do fluxo de aprovação em 29/11/2026:**

- Ambiente: Fedora, Docker Compose temporário e isolado, MariaDB 11.4. A base de teste começou com o schema anterior à moderação e um anúncio legado; o serviço Flask executou a migração no startup.
- Comando da suíte dentro do container: `BASE_URL=http://127.0.0.1:8081 ./run_integration_tests.sh`.
- Resultado: `29 passed in 3.11s`.
- Migração: o anúncio legado ficou `Aprovado`; inserts sem `status_aprovacao` ficaram `Pendente`; a API pública ocultou o pendente e a fila administrativa o retornou.
- Também foram exercitados os acessos a imagem pendente, aprovação, negação com remoção do registro/imagem, restrição de autorização, interface administrativa e roteamento de denúncias.
- O ambiente temporário foi removido após a execução. Nenhum `.env` do projeto foi lido ou alterado.

**Revalidação das correções finais em 30/11/2026:**

- Comando: `cd Server && ./run_integration_tests.sh`.
- Suíte: `test_crud.py`, `test_animal_approval_api.py` e `test_animal_approval_migration.py`.
- Resultado: `46 passed in 27.71s`; 0 falhas e 0 testes ignorados.
- Banco: MariaDB `11.4.13-MariaDB-ubu2404`.
- Projeto temporário: `tcc-approval-test-d40ff7feb5964458aae5402029fdc707`.
- Preflight confirmado: contexto Docker local Unix; containers, volume e rede tinham os rótulos exclusivos da execução; banco `MausTratosDB`, host `db`, hostname do container conferido, `APP_ENV=testing`, URL `http://app:8080`, rede interna e nenhuma porta publicada.
- O runner removeu somente os containers, o volume, a rede e as imagens identificadas desse projeto após confirmar a propriedade. Nenhum banco habitual foi usado; `.env` e `.env.local` foram excluídos dos contextos de build, não foram fornecidos aos containers e não foram modificados.
- A validação Windows 11/WAMP/MySQL continua pendente e não é coberta por este resultado MariaDB.

**Execução Docker mais recente registrada (data não registrada):**

- Comando: `./run_integration_tests.sh`, executado a partir de `Server/`.
- Suíte: `test_crud.py`, `test_animal_approval_api.py` e `test_animal_approval_migration.py`.
- Resultado: `53 passed in 5.48s`.
- Banco: MariaDB `11.4.13-MariaDB-ubu2404`.
- Projeto temporário: `tcc-approval-test-9b13dbd0583b462485c1b815faf6a1b8`.
- O preflight isolado foi aprovado; após a suíte, o runner removeu os containers, o volume, a rede e as imagens desse projeto temporário.
- A data exata da execução não foi registrada. Os resultados anteriores acima foram mantidos como histórico.

**Validação final da inicialização do schema em 01/12/2026:**

- Branch de validação: `codex/schema-init-validation-final`, baseada em `origin/main` no commit `e606241434fe5c1c5be955355bafb444e1cf041a`.
- Comando: `./run_integration_tests.sh`, executado a partir de `Server/`.
- Suíte: `test_crud.py`, `test_animal_approval_api.py` e `test_animal_approval_migration.py`.
- Resultado: `64 passed in 7.68s`.
- Banco: MariaDB `11.4.13-MariaDB-ubu2404`.
- Projeto temporário: `tcc-approval-test-46b1ac3d6a42402381db03a0cf0dadb4`.
- O preflight estático e o de colisão foram aprovados; o preflight em execução confirmou banco e volume exclusivos, rede interna e ausência de portas publicadas.
- A verificação de limpeza confirmou a propriedade dos recursos e o runner removeu os containers, o volume, a rede e as imagens desse projeto temporário.
- A validação Windows 11/WAMP/MySQL permanece pendente. As execuções anteriores foram mantidas acima como histórico.
