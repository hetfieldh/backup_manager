# Backup Manager

Aplicação local para Windows, Linux e macOS. Organiza cópias recorrentes por **perfil**, identifica o destino por um marcador próprio e guarda configurações e histórico em **SQLite**, sem servidor de banco de dados.

## Requisitos

- Python 3.10 ou superior
- Acesso de leitura às origens
- Acesso de gravação ao destino
- No Linux, `rsync` é recomendado para melhor desempenho; sem ele, o modo portátil continua disponível

O SQLite já faz parte do Python. Não é necessário instalar banco de dados.

## Iniciar

### Windows

Execute:

```text
start_windows.bat
```

### Linux ou macOS

```bash
chmod +x start_linux_mac.sh
./start_linux_mac.sh
```

A aplicação abre em:

```text
http://127.0.0.1:5000
```

Para impedir a abertura automática do navegador:

```bash
BACKUP_NO_BROWSER=1 python app.py
```

## Fluxo principal

1. Crie um perfil.
2. Escolha a pasta do disco ou unidade que receberá os backups.
3. Crie um ou mais backups ligados ao perfil.
4. Selecione as origens e, opcionalmente, uma subpasta de destino.
5. Execute um backup ou todos os backups do perfil.

Um backup não pode existir sem perfil.

## Perfis e identificação do destino

Ao criar um perfil, o aplicativo grava no destino:

```text
.backup-manager-target.json
```

Esse marcador contém um identificador exclusivo. Antes de executar uma cópia, o aplicativo confirma o marcador e a permissão de gravação.

Isso permite reconhecer o mesmo destino quando:

- a letra da unidade muda no Windows;
- o ponto de montagem muda no Linux;
- o volume é montado novamente em `/Volumes` no macOS.

Se o caminho existir, mas o marcador não corresponder ao perfil, o backup é bloqueado.

## Banco de dados

Configurações e histórico ficam em `backup_manager.db` na pasta de dados do usuário:

```text
Windows
%LOCALAPPDATA%\BackupManager\backup_manager.db

Linux
~/.local/share/backup-manager/backup_manager.db

macOS
~/Library/Application Support/BackupManager/backup_manager.db
```

É possível definir outra pasta com:

```bash
BACKUP_MANAGER_DATA_DIR=/caminho/desejado python app.py
```

O banco usa chaves estrangeiras, modo WAL e transações. Nenhuma instalação separada é necessária.

## Interface

A navegação foi reduzida a três áreas:

- **Backups:** execução e edição dos backups do perfil ativo;
- **Perfis:** destinos vinculados e disponibilidade;
- **Histórico:** resultados das últimas execuções.

O perfil ativo fica no topo. A interface sinaliza rapidamente se o destino está disponível, desconectado ou sem gravação.

## Organização da cópia

- Cada backup pode ter até 30 origens.
- Pastas são copiadas para uma pasta com o nome da origem.
- Arquivos são copiados diretamente para a subpasta do backup.
- Origens sobrepostas são bloqueadas.
- Nomes que colidiriam no destino são bloqueados.
- Links simbólicos são ignorados.
- Arquivos incompletos usam nomes temporários antes da publicação final.

## Modos

- **Atualizar alterados:** copia arquivos novos, com tamanho diferente ou data mais recente.
- **Manter existentes:** não substitui arquivos já presentes.
- **Sempre substituir:** copia novamente todos os arquivos.

## Segurança

- O servidor escuta somente em `127.0.0.1`.
- Apenas uma fila pode executar por vez.
- O destino é validado pelo perfil antes de cada backup.
- Origem e destino não podem se sobrepor.
- O caminho relativo do backup não pode sair da pasta do perfil.
- O cancelamento evita publicar arquivos finais incompletos.

## Testes

```bash
python -m pip install pytest
pytest -q
```

A suíte cobre o núcleo de cópia, filas, validações, SQLite, perfis, histórico e reconhecimento do marcador em outro ponto de montagem.

## Observação sobre versões anteriores

Esta versão inicia uma estrutura nova em SQLite. O antigo `data/presets.json` não é importado nem utilizado.
