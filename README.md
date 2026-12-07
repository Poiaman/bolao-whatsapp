# bolao-whatsapp

Bot de **bolão para grupo de WhatsApp** (Mega da Virada ou qualquer outro): posta uma enquete
"quem quer participar?", manda lembretes nos horários que você escolher com a lista de quem já entrou,
e no fim te manda o resumo no privado. Feito em *vibecoding* com o Claude, para um grupo de amigos
— 37 pessoas confirmadas em um dia.

Depois que a lista fecha, ele também **cobra no privado**: manda o valor e a chave Pix para cada
participante, recebe o comprovante (foto ou PDF), lê com o Claude, confere e te avisa.

Roda em cima do [WAHA](https://waha.devlike.pro) (WhatsApp HTTP API). Um arquivo Python
(a cobrança usa `anthropic` e `cryptography`, instalados pelo Dockerfile).

## Como funciona

1. Você cria o arquivo `dados/iniciar` → o bot posta no grupo a imagem + legenda + enquete
   (✅ Tô dentro! / ❌ Dessa vez não).
2. Cada voto chega pelo webhook `poll.vote` do WAHA e é guardado em `dados/state.json`.
3. Nos horários de `lembretes`, ele responde à enquete com:

   ```
   ⏰ Bolão da Mega da Virada 🍀

   Ainda não votou? A enquete está fixada no topo do grupo 📌 — é só tocar em ✅ Tô dentro!

   Já são 37 no bolão:
   • Ana
   • Bruno
   …
   ```

   A chamada vem **antes** da lista de propósito: o WhatsApp esconde o fim de mensagens longas
   atrás do "ler mais".
4. Em `ultima_chamada` manda o aviso final; em `fechamento` te manda no privado a lista numerada
   de confirmados e quantos disseram não.

Os nomes mostrados são os que **cada pessoa colocou no próprio WhatsApp** — nunca o nome salvo na
sua agenda (que pode ter apelidos que você não quer mostrar 😅).

## Cobrança (opcional)

Preencha o bloco `cobranca` do `config.json` (cota, prazo, textos) e `PIX_KEY`, `PIX_NOME` e
`ANTHROPIC_API_KEY` no `.env`. Sem esse bloco, o bot só faz a enquete.

1. Leia os textos e, se estiver tudo certo, crie `dados/cobranca_aprovada`. No horário de
   `primeira_cobranca` o bot chama cada um que votou ✅ no privado, **um a cada 30–60 s**
   (para o WhatsApp não achar que é spam):

   ```
   Oi, Ana! 👋 Aqui é o bot do bolão 🍀
   Você está no Bolão da Mega da Virada! Sua cota é de R$ 50,00.
   💸 Pix: ... ⏰ Prazo: até 15/12
   Depois de pagar, me manda o comprovante aqui mesmo (foto ou PDF) ...
   ```

2. Quando a pessoa manda o comprovante, o bot baixa o arquivo, guarda em `dados/comprovantes/` e pede
   ao Claude (Haiku, centavos por comprovante) para ler valor, data e destinatário.
   - **Tudo certo** (valor igual à cota, destinatário é você, data depois de `pagamentos_a_partir_de`):
     confirma para a pessoa e te avisa "✅ Ana pagou R$ 50 (12/48)".
   - **Algo estranho**: responde "vou conferir" e te encaminha o comprovante com o motivo.
     O bot nunca recusa sozinho: quem decide é você.
3. Comandos que **você** manda no privado do número do bot:
   - `/bolao` — quem pagou, quem falta, quem está para conferir;
   - `/cobrar` — lembrete só para quem ainda não pagou (não tem cobrança automática todo dia);
   - `/pago Ana` — confirma na mão (ex.: pagou em dinheiro) e avisa a pessoa.

Mensagens de texto que os participantes mandarem para o bot são repassadas para você.

> ⚠️ A leitura automática ajuda, mas **confira no extrato do banco** antes de registrar os jogos:
> comprovante de Pix é fácil de editar.

No WAHA, inclua o evento `message` no webhook (além de `poll.vote`).

## Instalação

Pré-requisito: um WAHA rodando e conectado ao número que vai postar (de preferência admin do grupo,
para fixar a enquete).

```bash
git clone https://github.com/Poiaman/bolao-whatsapp && cd bolao-whatsapp
cp .env.example .env                 # preencha chave do WAHA, grupo, seu chat e um token
cp config.example.json config.json   # textos, opções, datas dos lembretes
mkdir dados && cp sua-imagem.jpg dados/bolao.jpg   # opcional
docker compose up -d --build
```

Aponte o webhook da sessão do WAHA para o bot (eventos `poll.vote`, `poll.vote.failed` e, se usar a
cobrança, `message`):

```
http://host.docker.internal:3033/webhook/<WEBHOOK_TOKEN>
```

Teste: `curl localhost:3033` mostra `{"poll": false, ...}`. Quando estiver pronto:

```bash
touch dados/iniciar
```

Depois do bolão, pare o container e remova o webhook do WAHA.

## Dicas

- Se o bot reiniciar e um horário passar por mais de 45 min, aquele lembrete é pulado (não manda atrasado).
- Votos dados enquanto o bot estava fora do ar se perdem: peça para a pessoa tirar o voto e votar de novo.
- `curl localhost:3033` mostra a lista atual a qualquer momento.

## Licença

MIT — use, copie e modifique. Sugestões e melhorias são bem-vindas (issue ou pull request).
