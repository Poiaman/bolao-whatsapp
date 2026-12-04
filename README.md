# bolao-whatsapp

Bot de **bolão para grupo de WhatsApp** (Mega da Virada ou qualquer outro): posta uma enquete
"quem quer participar?", manda lembretes nos horários que você escolher com a lista de quem já entrou,
e no fim te manda o resumo no privado. Feito em *vibecoding* com o Claude, para um grupo de amigos
— 37 pessoas confirmadas em um dia.

Roda em cima do [WAHA](https://waha.devlike.pro) (WhatsApp HTTP API). Um arquivo Python, sem dependências.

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

## Instalação

Pré-requisito: um WAHA rodando e conectado ao número que vai postar (de preferência admin do grupo,
para fixar a enquete).

```bash
git clone https://github.com/Poiaman/bolao-whatsapp && cd bolao-whatsapp
cp .env.example .env                 # preencha chave do WAHA, grupo, seu chat e um token
cp config.example.json config.json   # textos, opções, datas dos lembretes
mkdir dados && cp sua-imagem.jpg dados/bolao.jpg   # opcional
docker compose up -d
```

Aponte o webhook da sessão do WAHA para o bot (eventos `poll.vote` e `poll.vote.failed`):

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
