# Changelog

## 2.0.0 - Perfis e SQLite

- Adiciona perfis obrigatórios para os destinos de backup.
- Substitui a persistência principal em JSON por SQLite embarcado.
- Adiciona marcador exclusivo para reconhecer o destino correto.
- Permite localizar o mesmo perfil após mudança de letra ou montagem.
- Adiciona histórico persistente de execuções.
- Adiciona enumeração de volumes em `/Volumes` no macOS.
- Reorganiza a interface em Backups, Perfis e Histórico.
- Compacta cabeçalho, formulários, cards e painel de progresso.
- Mantém o banco fora da pasta do programa, na área de dados do usuário.

# Alterações

## Motor de cópia simples com rsync

- No Linux, o motor principal passou a ser o `rsync` para acelerar pastas com muitas fotos e arquivos pequenos.
- Removidas a releitura, a comparação de amostras e a validação adicional de cada arquivo.
- Mantida a proteção mínima contra cópia parcial: o arquivo final só é publicado quando a transferência termina.
- Modos atualizar, manter existentes e sempre substituir foram mapeados para opções nativas do `rsync`.
- Progresso e cancelamento continuam disponíveis na interface.
- Se o `rsync` não estiver instalado, o sistema usa o fallback portátil em Python.

# Melhorias desta versão

## Cópia acelerada no Linux

- Arquivos grandes passam a usar `copy_file_range` quando origem e destino estão no mesmo sistema de arquivos.
- Backups para outro disco usam `sendfile`, evitando transportar cada bloco pela camada Python.
- Sistemas de arquivos que não aceitam essas chamadas continuam funcionando pela rotina portátil em blocos.
- Progresso e cancelamento são atualizados a cada bloco de kernel de 64 MB.
- Cada tentativa continua sendo gravada em arquivo `.part`, validada e publicada somente por substituição atômica.
- Uma tentativa nativa parcial é apagada antes de qualquer método alternativo, evitando mistura de conteúdos.
- Suíte ampliada para 32 testes automatizados, incluindo fallback e rejeição de cópia nativa adulterada.

# Melhorias desta versão

## Itens ocultos no explorador

- Arquivos e pastas ocultas deixam de aparecer por padrão.
- Novo checkbox **Mostrar itens ocultos** dentro do explorador.
- Preferência salva no navegador para os próximos acessos.
- Linux/macOS reconhecem nomes iniciados por ponto; Windows reconhece o atributo oculto.
- Contador informa quando há itens ocultos omitidos da pasta atual.
- Suíte ampliada para 28 testes automatizados.

# Melhorias desta versão

## Experiência no Linux

- Detecção automática de HDs externos, pendrives, partições adicionais e volumes de rede montados.
- Exibição dos discos diretamente em **Locais principais**, sem precisar navegar manualmente por `/media`.
- Indicação de caminho, sistema de arquivos, espaço livre e permissão de gravação.
- Lista de dispositivos conectados, mas ainda não montados, com orientação específica para o Linux Mint/Nemo.
- Botão **Atualizar discos** para reconhecer um volume recém-conectado ou montado sem reiniciar o Flask.
- Aviso mais claro quando um caminho em `/media`, `/run/media` ou `/mnt` deixou de estar disponível.
- Bloqueio visual da escolha de destinos somente para leitura e da criação de pastas sem permissão.
- Cards de backup passam a diferenciar destino desmontado de destino sem permissão de gravação.
- Detecção implementada com `lsblk` quando disponível e fallback para `/proc/self/mountinfo`, sem nova dependência Python.
- Suíte ampliada para 26 testes automatizados.

# Alterações desta versão

## Nova identidade visual do cabeçalho

- Logomarca baseada na imagem enviada, otimizada para uso no navegador.
- Cabeçalho compacto com ícone maior, título **Backup** e identificação da tela atual.
- Identificação dinâmica entre **Meus Backups**, **Novo Backup** e **Editar Backup**.
- Novos ícones vetoriais para alternar entre os modos claro e escuro.
- Inclusão da logomarca também como ícone da aba do navegador.
- Mantida a adaptação do cabeçalho para telas pequenas.

# Alterações desta versão

## Interface mais compacta e múltiplas origens

- Cards de **Meus Backups** mais baixos, com espaçamentos, textos auxiliares e ações compactados.
- Formulário **Novo Backup** reorganizado para ocupar menos espaço vertical.
- Inclusão de **Adicionar origem**, permitindo vários arquivos ou pastas em um único preset.
- Cada origem é copiada como um item separado dentro do mesmo destino.
- Presets antigos com uma única origem continuam compatíveis e são migrados automaticamente.
- Bloqueio de origens duplicadas, sobrepostas ou com nomes que colidiriam no destino.
- Progresso identifica qual origem do preset está sendo processada.
- Núcleo ampliado para 14 testes automatizados.

# Alterações

## Interface compacta e modo escuro

- Cabeçalho reduzido a uma barra discreta.
- Título simplificado para **Backup**.
- Remoção de “Backup Local” e do subtítulo do topo.
- Nova marca gráfica compacta para o sistema.
- Alternância entre modo claro e escuro.
- Tema salvo no navegador e preferência do sistema respeitada no primeiro acesso.
- Ajustes de contraste em cartões, formulários, diálogos e progresso.

# Alterações desta versão

## Fluxo e interface

- A aplicação sempre abre na tela **Meus Backups**.
- O formulário **Novo Backup** agora possui apenas as ações finais **Cancelar** e **Salvar e fechar**.
- Novos backups não são executados ao serem salvos; toda execução foi centralizada na lista principal.
- Inclusão de seleção por checkbox nos cards.
- Inclusão de **Executar selecionados** e **Executar tudo**.
- O progresso da execução aparece na mesma página da lista.
- Inclusão de uma ilustração local no topo da aplicação.
- Inclusão de **Nova pasta** no explorador de arquivos.

## Execução múltipla

- Nova fila no servidor para executar vários presets em sequência.
- A fila continua para o próximo item quando um backup falha ou está indisponível.
- Cancelamento interrompe o item atual e impede o início dos itens restantes.
- Atualizar a página recupera a fila em andamento.
- Resultado e data da última execução continuam sendo registrados individualmente em cada preset.

## Validação

- O núcleo possui 10 testes automatizados.
- Foram adicionados testes para execução sequencial e continuidade após um preset inválido.
- Sintaxe de Python, JavaScript e SVG validada.

## Variáveis de ambiente nos caminhos

- Suporte a `%VAR%` no estilo Windows, incluindo `%USERPROFILE%`, `%APPDATA%` e `%LOCALAPPDATA%`.
- Suporte a `$VAR`, `${VAR}` e `~` em Linux e macOS.
- O caminho original permanece gravado no preset; a expansão ocorre apenas na validação, disponibilidade, navegação e execução.
- Detecção de duplicidade e sobreposição passa a considerar o caminho efetivamente resolvido.

## Otimização do motor de cópia

- Removido o `fsync` obrigatório após cada arquivo.
- Cópia nativa do sistema operacional para arquivos comuns.
- Blocos aumentados de 1 MB para 16 MB em arquivos grandes.
- Atualizações de progresso agrupadas por tempo ou volume transferido.
- Logs individuais de arquivos copiados e ignorados substituídos por resumos periódicos.
- Arquivo temporário mantido até a validação e a substituição atômica.
- Validação de tamanho, estabilidade da origem e amostras de conteúdo antes da publicação.
- Novos testes impedem que uma cópia temporária divergente substitua um arquivo válido.
