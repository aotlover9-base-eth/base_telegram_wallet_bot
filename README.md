# Base Telegram Wallet Bot

A custodial Telegram wallet bot for Base mainnet. It can create or import EVM wallets, show balances, receive funds with QR codes, send ETH/ERC-20 tokens, fetch transaction history, and execute single-hop Uniswap V3 swaps on Base.

## Features

- New-user onboarding with create wallet or import wallet choices
- AES-GCM encrypted private keys and mnemonics stored in SQLite
- Persistent Telegram keyboard and inline action buttons
- Wallet view with address, QR code, and ETH balance
- Portfolio view for ETH and supported Base tokens
- Send flow for ETH plus common ERC-20 assets, with custom token contract support
- Amount prompts show available balance before confirmation
- Uniswap V3 swap quotes and execution on Base
- Transaction history through Basescan when an API key is configured
- Export passphrase protection for encrypted mnemonic display
- Configurable slippage and gas priority

## Tech Stack

- Python 3
- python-telegram-bot
- web3.py and eth-account
- SQLite
- cryptography AES-GCM
- Base mainnet RPC
- Uniswap V3 router/quoter contracts

## Requirements

- Python 3.11 or newer
- Telegram bot token from BotFather
- 32-byte `MASTER_KEY` for encrypting wallet secrets
- Optional Basescan API key for transaction history
- Optional custom Base RPC URL for better speed and reliability

## Setup

```bash
cd base_telegram_wallet_bot
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env`:

```bash
BOT_TOKEN=your_telegram_bot_token
MASTER_KEY=your_64_char_hex_master_key
BASESCAN_API_KEY=your_basescan_api_key
BASE_RPC_URL=
```

`BASE_RPC_URL` is optional. Without it, the bot uses `https://mainnet.base.org` and falls back to `https://base.llamarpc.com`.

## Generate `MASTER_KEY`

Use 32 random bytes encoded as hex:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

Keep this value offline and backed up. If `MASTER_KEY` is lost, encrypted wallet secrets in `wallets.sqlite3` cannot be decrypted. If it leaks, stored wallet secrets are at risk.

## Run

```bash
source .venv/bin/activate
python main.py
```

The SQLite database is created at `wallets.sqlite3` on first run.

## Commands

- `/start` - show onboarding or existing wallet menu
- `/import <private_key_or_mnemonic>` - import an existing wallet
- `/wallet` - show wallet address, QR code, and ETH balance
- `/receive` - show receive address and QR code
- `/balance` - show ETH and supported Base token balances
- `/send <address> <amount_ETH>` - shortcut for sending native ETH
- `/swap` - start interactive Uniswap V3 swap flow
- `/history` - show recent Base transactions through Basescan
- `/export` - view encrypted mnemonic after passphrase confirmation
- `/settings` - set slippage tolerance and gas priority
- `/help` - show command list

## Performance Settings

The defaults are tuned for responsive Telegram button flows:

```bash
BASE_RPC_TIMEOUT=6
BASE_RPC_READ_ATTEMPTS=2
ENABLE_FULL_TOKEN_SCAN=false
```

Set `ENABLE_FULL_TOKEN_SCAN=true` only if your RPC provider supports `alchemy_getTokenBalances`; public RPC endpoints often do not.

## Security Notes

This is a custodial wallet bot. The server can decrypt and sign with user keys when `MASTER_KEY` is present. Run it only on infrastructure you control, restrict filesystem access to `.env` and `wallets.sqlite3`, and never commit runtime secrets or wallet databases.

The bot never logs private keys, mnemonics, or `MASTER_KEY`. Plaintext mnemonic/private key material is shown only once during wallet creation or supplied by the user during import. Telegram chats are not a hardware wallet; users should move meaningful funds to self-custody cold storage.

## Base Contracts

- Base chain ID: `8453`
- SwapRouter02: `0x2626664c2603336E57B271c5C0b26F421741e481`
- Quoter V2: `0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a`
- WETH on Base: `0x4200000000000000000000000000000000000006`

## Repository Hygiene

The `.gitignore` excludes:

- `.env`
- `.venv/`
- Python caches
- SQLite wallet databases
- local logs and tool caches
