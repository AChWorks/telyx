# Test Network qualification fixture

This directory is an evidence-gathering fixture, not the Telyx product runtime, chosen stack, public CLI contract or simulator. It has no third-party dependencies.

## Prerequisites (operator-owned)

- An authorized dedicated user in the official [Telegram Test Network](https://core.telegram.org/bots/features#testing-your-bot), with only synthetic test data.
- A new bot created in the **test** BotFather, not an existing production bot, and no other poller or webhook for that bot.
- A dedicated isolated Linux environment with Python 3.10+ and TLS access to the Test Bot API.

Telegram's documented test-number registration and reported service behavior conflict (see [TDLib #3370](https://github.com/tdlib/td/issues/3370)). Use a currently supported official account-registration flow. The fixture never registers, signs in or obtains a user session. Operator participation is required; do not share codes, sessions or bot tokens in a chat, arguments, general logs or the repository.

## Run the bot-side fixture

From a trusted local terminal on the isolated test host:

```sh
python3 qualification/probe_bot.py --bot YOUR_DEDICATED_TEST_BOT_USERNAME
```

It prompts locally without echo for the dedicated bot token. For headless execution an operator may instead provision a regular, owner-only token file outside the repository and pass its path with `--token-file`. The script uses HTTPS and the fixed Test Bot API route only, verifies the expected bot identity, and refuses to disturb an existing webhook. It does not change webhooks or start another poller intentionally.

1. Observe the JSON `ready` event and its generated command.
2. From the authorized test account, send that exact command in the dedicated bot's private chat.
3. Observe the correlated reply and press its Confirm button.
4. Verify the message is edited to the confirmed text. Retain the sanitized JSON event sequence, message and update identities. Check the independently observed client-side events as well; bot-side output alone is not proof of client event delivery or reconnect.
5. Reconnect the independently authorized user client and repeat in a fresh fixture run with a fresh command. Do not blindly repeat a send after an uncertain outcome. Inspect the actual chat and retained evidence first.

`--seconds` configures the one-shot qualification window. Provider rejections and unknown outcomes are distinct failures; the fixture does not retry mutations, log token-bearing URLs, dump unrelated messages, or silently switch networks. The fixture ends after one successful callback/edit. A new run does not continue an earlier incomplete journey.

## Offline checks

```sh
cd qualification
python3 -m unittest -v
```

Unit tests supply synthetic update/result data and intercept the HTTPS client; they make no network calls and cannot demonstrate Test Network acceptance. A successful run of this fixture with a real user account still needs a separate user-client library qualification, session ownership/concurrency, and actual ChatGPT and Agent integration proof under [Issue #1](https://github.com/AChWorks/telyx/issues/1).
