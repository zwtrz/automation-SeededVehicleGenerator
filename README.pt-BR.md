# Automation Seed

[Read in English](README.md)

Eu queria digitar qualquer coisa e ganhar um carro aleatório para dirigir no BeamNG. A mesma seed deveria gerar o mesmo projeto. Podia sair um carro comum, um hatch feio ou uma coisa completamente absurda, com um motor que ninguém em sã consciência colocaria ali. Para mim, a graça era pegar o resultado e sair dirigindo.

O Automation Seed foi um experimento pessoal. Queria ainda ter ânimo para continuar, mas o projeto estava tomando um tempo que me faz falta. Encerrei o desenvolvimento. Se a ideia te interessar, fica o convite para fazer um fork e tocar o projeto por conta própria, do jeito que você achar melhor.

## Como usar

1. Tenha o Automation instalado. Para testar ou dirigir o carro, instale também o BeamNG.drive. Os testes do projeto usaram o Automation Steam build **25030173** e o BeamNG **0.40.6.0.312033**. O programa pode recusar outras versões do Automation.
2. Instale o [Microsoft Visual C++ Redistributable v14 para x64](https://learn.microsoft.com/pt-br/cpp/windows/latest-supported-vc-redist) se necessário. Baixe o executável de Windows em [Releases](../../releases). Ele não tem assinatura digital. Confira o SHA-256 com `Get-FileHash .\AutomationSeed.exe -Algorithm SHA256`.
3. Digite uma seed e escolha **.car only** para experimentar sem abrir os jogos. Para exportar, mantenha a janela isolada do Automation em primeiro plano, com interface em inglês, OCR de inglês instalado no Windows e área útil de 1280 × 800. Se outra janela tomar o foco, retome o mesmo carro pelo programa quando voltar ao Car Manager.
4. Use **Reveal vehicle** para ver os detalhes. Depois da exportação, pode salvar o ZIP, instalar o mod ou abrir o carro no BeamNG pelo programa. A instalação automática vem desativada.

**Fast** exporta e confere o ZIP. **Verified** também testa a física no Small Grid do BeamNG. **Play** abre o carro em uma sessão separada para dirigir. O teste automático confere movimento e outras condições básicas. Ele não avalia se o carro é bom de dirigir.

**Seed** usa o texto para determinar o resultado. **Inspired** tenta interpretar alguns pedidos em português e inglês. Por exemplo, pedir um Fusca de 1000 cv dá ao gerador um alvo de forma e potência, sem garantir que o Automation chegue a esse valor. Os códigos **AS1** registram a tentativa e as revisões usadas. Eles também contêm a seed em formato recuperável.

A interface continua com o Playable V2 como padrão para preferências novas. O V3 oferece volante e instrumentos animados em caráter experimental. O código V4 preserva a última tentativa, com trabalho incompleto em carros elétricos, pedidos de troca de motor e aplicação de emblemas. O executável inclui esse código. A interface continua sem seletor V4 e os novos caminhos ainda têm etapas sem validação nos jogos.

## Compilar

No Windows, com Python 3.11 ou mais recente e [uv](https://docs.astral.sh/uv/), abra o PowerShell na pasta do projeto.

```powershell
uv sync --locked --group build --python 3.11
uv run --locked python -m unittest discover -s tests -v
uv run --locked --group build pyinstaller --distpath dist/release --noconfirm packaging/AutomationSeed.spec
```

O executável sai em `dist/release/AutomationSeed.exe`. Para abrir a interface direto do código, use `Launch-GUI.cmd`. O gerador lê o catálogo da sua instalação do Automation. A publicação não inclui os jogos, saves, mods exportados ou arquivos locais de referência.

## Como foi desenvolver

Usei vários agentes de IA para escrever código, testar e tentar entender o exportador. Houve avanços reais, mas também gastei bastante tempo explicando o contexto de novo, acompanhando testes que se repetiam, gerenciando limites de uso e conferindo melhorias que só funcionavam em alguns carros. A dependência da janela do Automation em primeiro plano atrapalhava até o uso normal do computador. Aos poucos, gerenciar o desenvolvimento passou a ocupar mais tempo do que eu queria dedicar ao experimento.

O [registro técnico](docs/PROJECT.md) conta o que funcionou, o que ficou pela metade e as tentativas abandonadas. Também deixei [exemplos dos prompts](docs/PROMPTS.md) e [os dados que consegui recuperar sobre consumo de tokens](docs/USAGE.md).

O código original do projeto está sob a [licença MIT](LICENSE). Os componentes de terceiros mantêm suas próprias licenças.
