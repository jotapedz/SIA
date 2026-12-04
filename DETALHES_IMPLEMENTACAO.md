# Detalhes de implementação do SIA

Este arquivo reúne informações técnicas e operacionais que complementam o resumo do [README](README.md). Não substitui os requisitos nem decisões de política da instituição.

## Arquitetura

- **Frontend:** React, TypeScript e Vite.
- **API:** Python 3.11, FastAPI e SQLAlchemy assíncrono.
- **Serviços gerenciados:** Supabase Auth, PostgreSQL e Storage privado para fotos.
- O frontend autentica o usuário pelo Supabase Auth e envia o token ao backend. A API valida a sessão, consulta o perfil autorizado no PostgreSQL e executa as operações.
- As configurações locais ficam em `frontend/.env` e `backend/.env`; esses arquivos são ignorados pelo Git. Não inclua chaves, senhas ou tokens em arquivos versionados.

## Requisitos e validação

O README resume os requisitos como **Concluído** ou **Em andamento**. “Em andamento” significa que o fluxo está implementado, mas a validação prevista no checkpoint ainda precisa ser concluída e registrada. Atualize o status somente após conferir os critérios de aceitação com a equipe.

## Fluxos implementados

- **Relatórios:** seis tipos de formulário; o Cadastro usa três etapas, preserva escolhas ao navegar e valida categorias e detalhes obrigatórios. A gravação ocorre ao confirmar a ação final.
- **Histórico:** operações relevantes são registradas na mesma transação das alterações. Leituras comuns não criam eventos. O histórico do discente inclui eventos de seus relatórios relacionados. Valores de formulários e documentos não são copiados para a auditoria.
- **Edição concorrente:** discente e relatório usam versão/data esperada; conflito exige recarregar os dados antes de tentar novamente.
- **Exclusão lógica:** discentes e perfis não são apagados fisicamente. A exclusão os retira das consultas, preservando autoria e referências históricas. Cancelar um relatório não remove o registro.
- **Fotos:** JPG/PNG até 2 MB e 16 megapixels são normalizadas para JPEG, sem metadados, e armazenadas em bucket privado. Links assinados têm duração limitada; uploads e remoções passam pelo backend.
- **Atendimentos e contribuições:** registros incluem tipo, data, descrição, autor e vínculo opcional a relatório do mesmo discente. Ações em relatórios cancelados não são aceitas.
- **Termo de Ciência:** é armazenado o PDF fornecido pela equipe, limitado a 5 MB. O sistema não redige o termo, não atesta assinatura e não substitui a validação institucional. O download requer autenticação e gera auditoria.
- **Filtros:** listagem de discentes, usuários e relatórios oferece critérios de busca/filtro conforme a interface implementada; as opções não necessariamente cobrem todos os filtros sugeridos no levantamento inicial.

## Banco de dados e Supabase

As migrações ficam em `database/migrations` e devem ser avaliadas/aplicadas em ordem pelo responsável pelo banco. Não reaplique scripts sem verificar o estado do ambiente. A migração `0008_acompanhamento_termos.sql` cria as tabelas de acompanhamento e Termo de Ciência; ela foi aplicada no ambiente Supabase usado nesta sessão de desenvolvimento. Confirme o ambiente antes de qualquer implantação.

O backend usa `DATABASE_URL` (preferencialmente Session Pooler quando necessário). Operações administrativas do Auth e Storage usam segredo exclusivamente no backend. O bucket de fotos deve permanecer privado. URLs de redirecionamento, SMTP e política de confirmação de e-mail são configurações por ambiente, feitas no painel do Supabase, não pelas migrações SQL.

## Ambiente local reproduzível

Use o Python instalado e um ambiente virtual do próprio projeto. A pasta `backend/.venv` está no `.gitignore` e não deve ser commitada. Evite runtimes embutidos ou diretórios temporários: podem não conter a biblioteca padrão ou dependências correspondentes a `requirements.txt`.

No Windows, após instalar Python 3.11 e Node.js:

```powershell
cd backend
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Em outro terminal:

```powershell
cd frontend
npm install
npm run dev
```

Acesse o endereço local informado pelo Vite. Use a mesma hostname permitida em `CORS_ORIGINS` (por padrão, `http://localhost:5173`; não alterne entre `localhost` e `127.0.0.1`). Configure os arquivos `.env` a partir dos respectivos `.env.example`; não compartilhe seus valores.

## Verificações

```powershell
cd frontend
npm run build
npm test
cd ../backend
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Os testes automatizados devem usar dependências simuladas e não executar fluxos destrutivos contra dados reais. Login e validação funcional em ambiente compartilhado devem ser realizados manualmente pela equipe autorizada.
