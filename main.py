# Python was chosen for this production bot because python-telegram-bot provides a mature async Telegram framework, while web3.py, eth-account, SQLite, and cryptography give stable primitives for EVM signing, Base RPC calls, and AES-256 secret storage with minimal operational overhead.
import logging
import os
import asyncio
from decimal import Decimal

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import db
from chain import POPULAR_BASE_TOKENS, chain
from swap import BASE_TOKENS, execute_swap, quote_swap
from utils import UserRateLimiter, checksum_address, decode_revert_reason, esc, fmt_eth, fmt_token, parse_positive_decimal, qr_png_bytes
from wallet import decrypt_secret, encrypt_secret, generate_wallet, hash_passphrase, verify_passphrase, wallet_from_mnemonic, wallet_from_private_key


load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("base-wallet-bot")

send_swap_limiter = UserRateLimiter(max_calls=5, window_seconds=60)
pending_sends: dict[int, dict] = {}
send_asset_options: dict[int, list[dict]] = {}
pending_swaps: dict[int, dict] = {}
user_states: dict[int, dict] = {}


MAIN_BUTTONS = ReplyKeyboardMarkup(
    [
        [KeyboardButton("💼 Wallet"), KeyboardButton("💰 Balance"), KeyboardButton("📥 Receive")],
        [KeyboardButton("📤 Send"), KeyboardButton("🔁 Swap")],
        [KeyboardButton("🧾 History"), KeyboardButton("⚙️ Settings"), KeyboardButton("✨ Help")],
    ],
    resize_keyboard=True,
    is_persistent=True,
)


SEND_ASSET_CHOICES = [
    {"kind": "ETH", "symbol": "ETH", "decimals": 18},
    {"kind": "ERC20", "symbol": "USDC", "address": BASE_TOKENS["USDC"], "decimals": 6},
    {"kind": "ERC20", "symbol": "WETH", "address": BASE_TOKENS["WETH"], "decimals": 18},
    {"kind": "ERC20", "symbol": "DAI", "address": BASE_TOKENS["DAI"], "decimals": 18},
    {"kind": "ERC20", "symbol": "EURC", "address": BASE_TOKENS["EURC"], "decimals": 6},
]


def quick_actions() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("💼 Wallet", callback_data="nav_wallet"), InlineKeyboardButton("💰 Balance", callback_data="nav_balance")],
            [InlineKeyboardButton("📥 Receive", callback_data="nav_receive"), InlineKeyboardButton("📤 Send", callback_data="nav_send")],
            [InlineKeyboardButton("🔁 Swap", callback_data="nav_swap"), InlineKeyboardButton("⚙️ Settings", callback_data="nav_settings")],
        ]
    )


def compact_address(address: str) -> str:
    return f"{address[:6]}...{address[-4:]}"


def wallet_caption(address: str, balance_wei: int) -> str:
    return (
        "💼 <b>Base Wallet</b>\n"
        "━━━━━━━━━━━━━━━━\n"
        f"🔗 <b>Network</b> → Base Mainnet\n"
        f"📍 <b>Address</b> → <code>{esc(address)}</code>\n"
        f"Ξ <b>ETH</b> → <b>{esc(fmt_eth(balance_wei))}</b>\n\n"
        "Tap a button below for your next move."
    )


def receive_caption(address: str) -> str:
    return (
        "📥 <b>Receive on Base</b>\n"
        "━━━━━━━━━━━━━━━━\n"
        f"Send ETH or Base tokens to:\n<code>{esc(address)}</code>\n\n"
        "Scan the QR or tap the address to copy."
    )


def balance_message(eth_balance: int, tokens: list[dict]) -> str:
    lines = [
        "💰 <b>Portfolio on Base</b>",
        "━━━━━━━━━━━━━━━━",
        f"Ξ <b>ETH</b> → <code>{esc(fmt_eth(eth_balance))}</code>",
    ]
    if tokens:
        lines.append("")
        lines.append("🪙 <b>Base Tokens</b>")
        for token in tokens:
            lines.append(f"• <b>{esc(token['symbol'])}</b> → <code>{esc(token['balance'])}</code>")
    else:
        lines.append("")
        lines.append("🪙 <b>Base Tokens</b>")
        lines.append("• No supported token balances found yet.")
    lines.append("")
    lines.append("Use 🔁 Swap or 📤 Send when you are ready.")
    return "\n".join(lines)


def token_symbol_line() -> str:
    return ", ".join(["ETH", *BASE_TOKENS.keys()])


def normalize_contract_address(address: str) -> str:
    value = address.strip()
    if value.startswith("0x"):
        value = "0x" + value[2:].lower()
    return chain.w3.to_checksum_address(value)


def login_actions() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Create new wallet", callback_data="onboard_create")],
            [InlineKeyboardButton("Import wallet", callback_data="onboard_import")],
        ]
    )


def send_asset_keyboard(assets: list[dict]) -> InlineKeyboardMarkup:
    rows = []
    for index, asset in enumerate(assets):
        label = asset["symbol"]
        if asset.get("balance"):
            label = f"{label} - {asset['balance']}"
        rows.append([InlineKeyboardButton(label, callback_data=f"sendasset_{index}")])
    rows.append([InlineKeyboardButton("Paste token contract", callback_data="sendasset_custom")])
    return InlineKeyboardMarkup(rows)


def amount_to_raw(amount: Decimal, decimals: int) -> int:
    raw = amount * (Decimal(10) ** decimals)
    if raw != raw.to_integral_value():
        raise ValueError(f"Amount has too many decimal places. This token supports {decimals} decimals.")
    return int(raw)


def common_send_assets() -> list[dict]:
    assets = [{"kind": "ETH", "symbol": "ETH", "decimals": 18}]
    for symbol, token in POPULAR_BASE_TOKENS.items():
        assets.append(
            {
                "kind": "ERC20",
                "symbol": symbol,
                "address": normalize_contract_address(token["address"]),
                "decimals": token["decimals"],
            }
        )
    return assets


async def start_send_flow(update: Update, user_id: int) -> None:
    try:
        require_wallet(user_id)
    except Exception as exc:
        await reply_text(update, f"❌ Send is not ready yet\n{esc(decode_revert_reason(exc))}", parse_mode=ParseMode.HTML)
        return
    assets = common_send_assets()
    send_asset_options[user_id] = assets
    user_states[user_id] = {"flow": "send", "step": "asset"}
    await reply_text(
        update,
        "📤 <b>Send on Base</b>\n"
        "Step 1/3 → Choose the asset to send.\n\n"
        "For another Base token, use Paste token contract.",
        parse_mode=ParseMode.HTML,
        reply_markup=send_asset_keyboard(assets),
    )


async def start_send_flow_from_chat(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        require_wallet(user_id)
    except Exception as exc:
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"❌ Send is not ready yet\n{decode_revert_reason(exc)}",
            reply_markup=MAIN_BUTTONS,
        )
        return
    assets = common_send_assets()
    send_asset_options[user_id] = assets
    user_states[user_id] = {"flow": "send", "step": "asset"}
    await context.bot.send_message(
        chat_id=chat_id,
        text="📤 Send on Base\nStep 1/3 → Choose the asset to send.",
        reply_markup=send_asset_keyboard(assets),
    )


async def prompt_send_address(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE, asset: dict) -> None:
    user_states[user_id] = {"flow": "send", "step": "address", "asset": asset}
    await context.bot.send_message(
        chat_id=chat_id,
        text=f"📤 Send {asset['symbol']}\nStep 2/3 → Send the recipient Base address.",
        reply_markup=MAIN_BUTTONS,
    )


async def prompt_send_amount(update: Update, state: dict) -> None:
    asset = state["asset"]
    row = require_wallet(update.effective_user.id)
    if asset["kind"] == "ETH":
        raw = await chain.eth_balance(row["address"])
    else:
        raw = await chain.token_balance(asset["address"], row["address"])
    asset["raw"] = raw
    asset["balance"] = fmt_token(raw, asset["decimals"])
    await reply_text(
        update,
        "📤 <b>Send {symbol}</b>\n"
        "Step 3/3 → Amount to send?\n\n"
        "Available balance → <b>{balance} {symbol}</b>".format(
            symbol=esc(asset["symbol"]),
            balance=esc(asset["balance"]),
        ),
        parse_mode=ParseMode.HTML,
    )


def send_v2_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("ETH", callback_data="sendv2_asset_ETH"), InlineKeyboardButton("USDC", callback_data="sendv2_asset_USDC")],
            [InlineKeyboardButton("WETH", callback_data="sendv2_asset_WETH"), InlineKeyboardButton("DAI", callback_data="sendv2_asset_DAI")],
            [InlineKeyboardButton("EURC", callback_data="sendv2_asset_EURC")],
            [InlineKeyboardButton("Paste token contract", callback_data="sendv2_asset_CUSTOM")],
        ]
    )


def send_v2_asset(symbol: str) -> dict:
    for asset in SEND_ASSET_CHOICES:
        if asset["symbol"] == symbol:
            selected = dict(asset)
            if selected["kind"] == "ERC20":
                selected["address"] = normalize_contract_address(selected["address"])
            return selected
    raise ValueError("Unsupported send asset.")


async def send_v2_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    try:
        require_wallet(user_id)
    except Exception as exc:
        await reply_text(update, f"❌ No wallet ready\n{esc(decode_revert_reason(exc))}", parse_mode=ParseMode.HTML)
        return
    user_states[user_id] = {"flow": "send_v2", "step": "asset"}
    await reply_text(
        update,
        "📤 <b>Send on Base</b>\n"
        "Step 1/4 → Choose asset.",
        parse_mode=ParseMode.HTML,
        reply_markup=send_v2_keyboard(),
    )


async def send_v2_start_chat(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        require_wallet(user_id)
    except Exception as exc:
        await context.bot.send_message(chat_id=chat_id, text=f"❌ No wallet ready\n{decode_revert_reason(exc)}", reply_markup=MAIN_BUTTONS)
        return
    user_states[user_id] = {"flow": "send_v2", "step": "asset"}
    await context.bot.send_message(
        chat_id=chat_id,
        text="📤 Send on Base\nStep 1/4 → Choose asset.",
        reply_markup=send_v2_keyboard(),
    )


async def send_v2_prompt_address(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE, asset: dict) -> None:
    user_states[user_id] = {"flow": "send_v2", "step": "address", "asset": asset}
    await context.bot.send_message(
        chat_id=chat_id,
        text=f"📤 Send {asset['symbol']}\nStep 2/4 → Send recipient Base address.",
        reply_markup=MAIN_BUTTONS,
    )


async def send_v2_prompt_amount(update: Update, state: dict) -> None:
    row = require_wallet(update.effective_user.id)
    asset = state["asset"]
    if asset["kind"] == "ETH":
        raw = await chain.eth_balance(row["address"])
    else:
        raw = await chain.token_balance(asset["address"], row["address"])
    asset["raw"] = raw
    asset["balance"] = fmt_token(raw, asset["decimals"])
    await reply_text(
        update,
        "📤 <b>Send {symbol}</b>\n"
        "Step 3/4 → Enter amount.\n\n"
        "Available balance → <b>{balance} {symbol}</b>".format(
            symbol=esc(asset["symbol"]),
            balance=esc(asset["balance"]),
        ),
        parse_mode=ParseMode.HTML,
    )


async def send_v2_asset_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    state = user_states.get(user_id)
    if not state or state.get("flow") != "send_v2" or state.get("step") != "asset":
        await query.edit_message_text("Send flow expired. Tap Send again.")
        return
    symbol = query.data.removeprefix("sendv2_asset_")
    if symbol == "CUSTOM":
        state["step"] = "custom_asset"
        await query.edit_message_text("Paste the Base token contract address.")
        return
    try:
        asset = send_v2_asset(symbol)
    except Exception as exc:
        await query.edit_message_text(f"Asset error: {decode_revert_reason(exc)}")
        return
    await query.edit_message_reply_markup(reply_markup=None)
    await send_v2_prompt_address(query.message.chat_id, user_id, context, asset)


async def continue_send_v2(update: Update, context: ContextTypes.DEFAULT_TYPE, state: dict) -> None:
    user_id = update.effective_user.id
    text = update.message.text.strip()
    step = state.get("step")
    if step == "asset":
        symbol = text.upper()
        if symbol == "CUSTOM":
            state["step"] = "custom_asset"
            await reply_text(update, "Paste the Base token contract address.")
            return
        try:
            asset = send_v2_asset(symbol)
        except Exception:
            await reply_text(update, "Choose an asset with the buttons, or type ETH, USDC, WETH, DAI, or EURC.")
            return
        state["asset"] = asset
        state["step"] = "address"
        await reply_text(update, f"📤 <b>Send {esc(asset['symbol'])}</b>\nStep 2/4 → Send recipient Base address.", parse_mode=ParseMode.HTML)
        return
    if step == "custom_asset":
        try:
            token_address = normalize_contract_address(text)
            symbol, decimals = await chain.token_metadata(token_address)
            state["asset"] = {"kind": "ERC20", "symbol": symbol, "address": token_address, "decimals": decimals}
            state["step"] = "address"
            await reply_text(update, f"📤 <b>Send {esc(symbol)}</b>\nStep 2/4 → Send recipient Base address.", parse_mode=ParseMode.HTML)
        except Exception as exc:
            await reply_text(update, f"Token error: {esc(decode_revert_reason(exc))}", parse_mode=ParseMode.HTML)
        return
    if step == "address":
        try:
            state["to"] = checksum_address(text)
            state["step"] = "amount"
            await send_v2_prompt_amount(update, state)
        except Exception as exc:
            await reply_text(update, esc(decode_revert_reason(exc)), parse_mode=ParseMode.HTML)
        return
    if step == "amount":
        try:
            asset = state["asset"]
            amount = parse_positive_decimal(text)
            amount_raw = amount_to_raw(amount, asset["decimals"])
            if amount_raw > int(asset.get("raw", 0)):
                await reply_text(update, f"⚠️ Amount exceeds available balance of {esc(asset.get('balance', '0'))} {esc(asset['symbol'])}.", parse_mode=ParseMode.HTML)
                return
            pending_sends[user_id] = {"to": state["to"], "amount": amount, "amount_raw": amount_raw, "asset": asset}
            user_states.pop(user_id, None)
            await update.message.reply_text(
                "🚀 <b>Confirm send</b>\n"
                "━━━━━━━━━━━━━━━━\n"
                f"To → <code>{esc(state['to'])}</code>\n"
                f"Asset → <b>{esc(asset['symbol'])}</b>\n"
                f"Amount → <b>{esc(amount)} {esc(asset['symbol'])}</b>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Yes", callback_data="sendv2_yes"), InlineKeyboardButton("No", callback_data="sendv2_no")]]),
            )
        except Exception as exc:
            await reply_text(update, esc(decode_revert_reason(exc)), parse_mode=ParseMode.HTML)


async def send_v2_confirm_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    if query.data == "sendv2_no":
        pending_sends.pop(user_id, None)
        await query.edit_message_text("❌ Send cancelled.")
        return
    pending = pending_sends.pop(user_id, None)
    if not pending:
        await query.edit_message_text("No pending send found. Tap Send again.")
        return
    try:
        await query.edit_message_text("📡 Broadcasting transaction...")
        settings = db.get_settings(user_id)
        asset = pending["asset"]
        if asset["kind"] == "ETH":
            tx_hash = await chain.send_eth(private_key_for(user_id), pending["to"], pending["amount"], settings["gas_priority"])
        else:
            tx_hash = await chain.send_token(private_key_for(user_id), asset["address"], pending["to"], pending["amount_raw"], settings["gas_priority"])
        await query.edit_message_text(f"✅ Sent on Base\n\n🔎 Tx → https://basescan.org/tx/{tx_hash}")
    except Exception as exc:
        await query.edit_message_text(f"❌ Transaction failed\n\n{decode_revert_reason(exc)}")


async def reply_text(update: Update, text: str, **kwargs) -> None:
    kwargs.setdefault("reply_markup", MAIN_BUTTONS)
    await update.message.reply_text(text, **kwargs)


async def reply_photo(update: Update, **kwargs) -> None:
    kwargs.setdefault("reply_markup", MAIN_BUTTONS)
    await update.message.reply_photo(**kwargs)


def require_wallet(user_id: int):
    row = db.get_wallet(user_id)
    if not row:
        raise ValueError("No wallet found. Use /start first.")
    return row


def store_wallet(user_id: int, material) -> None:
    db.upsert_wallet(
        user_id,
        material.address,
        encrypt_secret(material.private_key),
        encrypt_secret(material.mnemonic or ""),
    )


def private_key_for(user_id: int) -> str:
    return decrypt_secret(require_wallet(user_id)["encrypted_privkey"])


async def create_new_wallet(update: Update, user_id: int) -> None:
    material = generate_wallet()
    store_wallet(user_id, material)
    user_states[user_id] = {"flow": "set_passphrase"}
    await update.effective_chat.send_message(
        "✅ <b>Base wallet created</b>\n"
        "━━━━━━━━━━━━━━━━\n"
        f"📍 <b>Address</b>\n<code>{esc(material.address)}</code>\n\n"
        "🔐 <b>One-time backup view</b>\n"
        "Save this now. The bot will not show the plaintext mnemonic/private key again.\n\n"
        f"🧠 <b>Mnemonic</b>\n<code>{esc(material.mnemonic)}</code>\n\n"
        f"🗝 <b>Private key</b>\n<code>{esc(material.private_key)}</code>\n\n"
        "➡️ Now send a passphrase for export confirmation. Do not reuse your Telegram password.",
        parse_mode=ParseMode.HTML,
        reply_markup=MAIN_BUTTONS,
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    existing = db.get_wallet(user_id)
    if existing:
        await update.message.reply_text(
            "👋 <b>Welcome back</b>\n"
            "━━━━━━━━━━━━━━━━\n"
            f"Your Base wallet is ready:\n<code>{esc(existing['address'])}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=quick_actions(),
        )
        await update.message.reply_text("Choose an action from the menu below ↓", reply_markup=MAIN_BUTTONS)
        return
    await update.message.reply_text(
        "👋 <b>Base Wallet</b>\n"
        "━━━━━━━━━━━━━━━━\n"
        "Choose how you want to begin.",
        parse_mode=ParseMode.HTML,
        reply_markup=login_actions(),
    )


async def import_wallet(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    secret = " ".join(context.args).strip()
    if not secret:
        user_states[user_id] = {"flow": "import_wallet"}
        await reply_text(update, "📥 <b>Import wallet</b>\nSend the private key or mnemonic phrase. I will delete the message when Telegram allows it.", parse_mode=ParseMode.HTML)
        return
    await finish_import(update, user_id, secret)


async def finish_import(update: Update, user_id: int, secret: str) -> None:
    try:
        material = wallet_from_private_key(secret) if secret.startswith("0x") and len(secret) == 66 else wallet_from_mnemonic(secret)
        store_wallet(user_id, material)
        user_states[user_id] = {"flow": "set_passphrase"}
        try:
            await update.message.delete()
        except Exception:
            pass
        await update.effective_chat.send_message(
            "✅ <b>Wallet imported</b>\n"
            "━━━━━━━━━━━━━━━━\n"
            f"📍 <code>{esc(material.address)}</code>\n\n"
            "➡️ Send a passphrase for export confirmation.",
            parse_mode=ParseMode.HTML,
        )
    except Exception as exc:
        await update.effective_chat.send_message(f"Import failed: {esc(decode_revert_reason(exc))}", parse_mode=ParseMode.HTML)


async def wallet_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        row = require_wallet(update.effective_user.id)
        balance = await chain.eth_balance(row["address"])
        await reply_photo(
            update,
            photo=qr_png_bytes(row["address"]),
            caption=wallet_caption(row["address"], balance),
            parse_mode=ParseMode.HTML,
            reply_markup=quick_actions(),
        )
    except Exception as exc:
        await reply_text(update, esc(decode_revert_reason(exc)), parse_mode=ParseMode.HTML)


async def receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    row = require_wallet(update.effective_user.id)
    await reply_photo(
        update,
        photo=qr_png_bytes(row["address"]),
        caption=receive_caption(row["address"]),
        parse_mode=ParseMode.HTML,
        reply_markup=quick_actions(),
    )


async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        row = require_wallet(update.effective_user.id)
        eth_balance, tokens = await asyncio.gather(
            chain.eth_balance(row["address"]),
            chain.top_token_balances(row["address"]),
        )
        await update.message.reply_text(balance_message(eth_balance, tokens), parse_mode=ParseMode.HTML, reply_markup=quick_actions())
        await update.message.reply_text("Choose an action below ↓", reply_markup=MAIN_BUTTONS)
    except Exception as exc:
        await reply_text(update, f"Network issue, retrying failed: {esc(decode_revert_reason(exc))}", parse_mode=ParseMode.HTML)


async def send_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not send_swap_limiter.allow(user_id):
        await reply_text(update, "⏳ Slow down a bit. You can send/swap up to 5 times per minute.")
        return
    args = context.args or []
    if len(args) != 2:
        await send_v2_start(update, context)
        return
    try:
        row = require_wallet(user_id)
        to_address = checksum_address(args[0])
        amount = parse_positive_decimal(args[1])
        amount_wei = chain.w3.to_wei(amount, "ether")
        if amount_wei > await chain.eth_balance(row["address"]):
            await reply_text(update, "⚠️ Amount exceeds wallet balance.")
            return
        pending_sends[user_id] = {"to": to_address, "amount": amount, "asset": {"kind": "ETH", "symbol": "ETH", "decimals": 18}}
        await update.message.reply_text(
            "🚀 <b>Confirm send</b>\n"
            "━━━━━━━━━━━━━━━━\n"
            f"To → <code>{esc(to_address)}</code>\n"
            f"Amount → <b>{esc(amount)} ETH</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Yes", callback_data="send_yes"), InlineKeyboardButton("No", callback_data="send_no")]]),
        )
    except Exception as exc:
        await update.message.reply_text(esc(decode_revert_reason(exc)), parse_mode=ParseMode.HTML)


async def onboarding_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    if db.get_wallet(user_id):
        await query.edit_message_text("A wallet already exists for this Telegram account.")
        await context.bot.send_message(chat_id=query.message.chat_id, text="Choose an action below ↓", reply_markup=MAIN_BUTTONS)
        return
    if query.data == "onboard_create":
        await query.edit_message_reply_markup(reply_markup=None)
        await create_new_wallet(update, user_id)
    elif query.data == "onboard_import":
        user_states[user_id] = {"flow": "import_wallet"}
        await query.edit_message_text(
            "📥 <b>Import wallet</b>\n"
            "Send the private key or mnemonic phrase. I will delete the message when Telegram allows it.",
            parse_mode=ParseMode.HTML,
        )


async def send_asset_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    state = user_states.get(user_id)
    if not state or state.get("flow") != "send" or state.get("step") != "asset":
        await query.edit_message_text("⚠️ No active send flow found.")
        return
    if query.data == "sendasset_custom":
        state["step"] = "custom_asset"
        await query.edit_message_text("Paste the Base token contract address you want to send.")
        return
    try:
        index = int(query.data.removeprefix("sendasset_"))
        asset = send_asset_options.get(user_id, [])[index]
    except Exception:
        await query.edit_message_text("⚠️ Asset choice expired. Tap Send again.")
        return
    await query.edit_message_reply_markup(reply_markup=None)
    await prompt_send_address(query.message.chat_id, user_id, context, asset)


async def send_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    if query.data == "send_no":
        pending_sends.pop(user_id, None)
        await query.edit_message_text("❌ Send cancelled.")
        return
    pending = pending_sends.pop(user_id, None)
    if not pending:
        await query.edit_message_text("⚠️ No pending send found.")
        return
    try:
        await query.edit_message_text("📡 Broadcasting on Base...\nIf the network is busy, I will retry.")
        settings = db.get_settings(user_id)
        asset = pending["asset"]
        if asset["kind"] == "ETH":
            tx_hash = await chain.send_eth(private_key_for(user_id), pending["to"], pending["amount"], settings["gas_priority"])
        else:
            tx_hash = await chain.send_token(private_key_for(user_id), asset["address"], pending["to"], pending["amount_raw"], settings["gas_priority"])
        await query.edit_message_text(f"✅ Sent on Base\n\n🔎 Tx → https://basescan.org/tx/{tx_hash}")
    except Exception as exc:
        await query.edit_message_text(f"❌ Transaction failed\n\n{decode_revert_reason(exc)}")


async def swap_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if not send_swap_limiter.allow(user_id):
        await reply_text(update, "⏳ Slow down a bit. You can send/swap up to 5 times per minute.")
        return
    require_wallet(user_id)
    user_states[user_id] = {"flow": "swap", "step": "token_in"}
    await reply_text(
        update,
        "🔁 <b>Swap on Base</b>\n"
        "Step 1/3 → Token in?\n\n"
        f"Popular symbols → <code>{esc(token_symbol_line())}</code>\n"
        "You can also paste a Base token contract.",
        parse_mode=ParseMode.HTML,
    )


async def continue_swap(update: Update, context: ContextTypes.DEFAULT_TYPE, state: dict) -> None:
    user_id = update.effective_user.id
    text = update.message.text.strip()
    step = state["step"]
    if step == "token_in":
        state["token_in"] = text
        state["step"] = "token_out"
        await reply_text(
            update,
            "🔁 <b>Swap on Base</b>\n"
            "Step 2/3 → Token out?\n\n"
            f"Popular symbols → <code>{esc(token_symbol_line())}</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    if step == "token_out":
        state["token_out"] = text
        state["step"] = "amount"
        await reply_text(update, "🔁 <b>Swap on Base</b>\nStep 3/3 → Amount to swap?", parse_mode=ParseMode.HTML)
        return
    try:
        amount = parse_positive_decimal(text)
        settings = db.get_settings(user_id)
        await reply_text(update, "🔎 Fetching the best Uniswap V3 quote on Base...")
        quote = await quote_swap(state["token_in"], state["token_out"], amount, settings["slippage_bps"])
        pending_swaps[user_id] = {"quote": quote}
        user_states.pop(user_id, None)
        out = Decimal(quote.amount_out) / (Decimal(10) ** quote.token_out_decimals)
        await update.message.reply_text(
            "⚡ <b>Confirm swap</b>\n"
            "━━━━━━━━━━━━━━━━\n"
            f"Expected output → <b>{esc(out.normalize())} {esc(quote.token_out_symbol)}</b>\n"
            f"Pool fee → {Decimal(quote.fee) / Decimal(10000)}%\n"
            f"Slippage → {Decimal(settings['slippage_bps']) / Decimal(100)}%\n"
            f"Price impact → {quote.price_impact}%\n"
            f"Estimated gas → ${quote.gas_usd.quantize(Decimal('0.01'))}",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Yes", callback_data="swap_yes"), InlineKeyboardButton("No", callback_data="swap_no")]]),
        )
    except Exception as exc:
        user_states.pop(user_id, None)
        await reply_text(update, f"❌ <b>Quote failed</b>\n{esc(decode_revert_reason(exc))}", parse_mode=ParseMode.HTML)


async def continue_send(update: Update, context: ContextTypes.DEFAULT_TYPE, state: dict) -> None:
    user_id = update.effective_user.id
    text = update.message.text.strip()
    if state["step"] == "asset":
        choice = text.upper()
        assets = send_asset_options.get(user_id) or common_send_assets()
        asset = next((item for item in assets if item["symbol"].upper() == choice), None)
        if not asset:
            await reply_text(update, "Choose an asset from the buttons, type a listed symbol, or use Paste token contract.")
            return
        state["asset"] = asset
        state["step"] = "address"
        await reply_text(update, f"📤 <b>Send {esc(asset['symbol'])}</b>\nStep 2/3 → Send the recipient Base address.", parse_mode=ParseMode.HTML)
        return
    if state["step"] == "custom_asset":
        try:
            row = require_wallet(user_id)
            token_address = checksum_address(text)
            symbol, decimals = await chain.token_metadata(token_address)
            raw = await chain.token_balance(token_address, row["address"])
            asset = {
                "kind": "ERC20",
                "symbol": symbol,
                "address": token_address,
                "decimals": decimals,
                "raw": raw,
                "balance": fmt_token(raw, decimals),
            }
            state["asset"] = asset
            state["step"] = "address"
            await reply_text(update, f"📤 <b>Send {esc(symbol)}</b>\nStep 2/3 → Send the recipient Base address.", parse_mode=ParseMode.HTML)
        except Exception as exc:
            await reply_text(update, esc(decode_revert_reason(exc)), parse_mode=ParseMode.HTML)
        return
    if state["step"] == "address":
        try:
            state["to"] = checksum_address(text)
            state["step"] = "amount"
            await prompt_send_amount(update, state)
        except Exception as exc:
            await reply_text(update, esc(decode_revert_reason(exc)), parse_mode=ParseMode.HTML)
        return
    try:
        row = require_wallet(user_id)
        asset = state["asset"]
        amount = parse_positive_decimal(text)
        amount_raw = amount_to_raw(amount, asset["decimals"])
        if asset["kind"] == "ETH":
            live_balance = await chain.eth_balance(row["address"])
        else:
            live_balance = await chain.token_balance(asset["address"], row["address"])
        if amount_raw > live_balance:
            await reply_text(update, f"⚠️ Amount exceeds available balance of {esc(fmt_token(live_balance, asset['decimals']))} {esc(asset['symbol'])}.", parse_mode=ParseMode.HTML)
            return
        pending_sends[user_id] = {"to": state["to"], "amount": amount, "amount_raw": amount_raw, "asset": asset}
        user_states.pop(user_id, None)
        await update.message.reply_text(
            "🚀 <b>Confirm send</b>\n"
            "━━━━━━━━━━━━━━━━\n"
            f"To → <code>{esc(state['to'])}</code>\n"
            f"Asset → <b>{esc(asset['symbol'])}</b>\n"
            f"Amount → <b>{esc(amount)} {esc(asset['symbol'])}</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Yes", callback_data="send_yes"), InlineKeyboardButton("No", callback_data="send_no")]]),
        )
    except Exception as exc:
        await reply_text(update, esc(decode_revert_reason(exc)), parse_mode=ParseMode.HTML)


async def swap_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    if query.data == "swap_no":
        pending_swaps.pop(user_id, None)
        await query.edit_message_text("❌ Swap cancelled.")
        return
    pending = pending_swaps.pop(user_id, None)
    if not pending:
        await query.edit_message_text("⚠️ No pending swap found.")
        return
    try:
        await query.edit_message_text("⚡ Executing swap on Base...\nApprovals and routing are handled automatically.")
        settings = db.get_settings(user_id)
        approve_hash, swap_hash = await execute_swap(private_key_for(user_id), pending["quote"], settings["gas_priority"])
        text = f"✅ Swap complete\n\n🔎 Tx → https://basescan.org/tx/{swap_hash}"
        if approve_hash:
            text = f"✅ Approval → https://basescan.org/tx/{approve_hash}\n\n{text}"
        await query.edit_message_text(text)
    except Exception as exc:
        await query.edit_message_text(f"❌ Swap failed\n\n{decode_revert_reason(exc)}")


async def nav_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    action = query.data.removeprefix("nav_")
    user_id = query.from_user.id
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass
    if action == "wallet":
        await show_wallet(query.message.chat_id, user_id, context)
    elif action == "balance":
        await show_balance(query.message.chat_id, user_id, context)
    elif action == "receive":
        await show_receive(query.message.chat_id, user_id, context)
    elif action == "send":
        await send_v2_start_chat(query.message.chat_id, user_id, context)
    elif action == "swap":
        user_states[user_id] = {"flow": "swap", "step": "token_in"}
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text="🔁 Swap on Base\n"
            "Step 1/3 → Token in?\n\n"
            f"Popular symbols → {token_symbol_line()}\n"
            "You can also paste a Base token contract.",
            reply_markup=MAIN_BUTTONS,
        )
    elif action == "settings":
        await show_settings(query.message.chat_id, user_id, context)


async def show_wallet(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    row = require_wallet(user_id)
    balance = await chain.eth_balance(row["address"])
    await context.bot.send_photo(
        chat_id=chat_id,
        photo=qr_png_bytes(row["address"]),
        caption=wallet_caption(row["address"], balance),
        parse_mode=ParseMode.HTML,
        reply_markup=quick_actions(),
    )
    await context.bot.send_message(chat_id=chat_id, text="Main menu is below.", reply_markup=MAIN_BUTTONS)


async def show_receive(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    row = require_wallet(user_id)
    await context.bot.send_photo(
        chat_id=chat_id,
        photo=qr_png_bytes(row["address"]),
        caption=receive_caption(row["address"]),
        parse_mode=ParseMode.HTML,
        reply_markup=quick_actions(),
    )
    await context.bot.send_message(chat_id=chat_id, text="Main menu is below.", reply_markup=MAIN_BUTTONS)


async def show_balance(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    row = require_wallet(user_id)
    eth_balance, tokens = await asyncio.gather(
        chain.eth_balance(row["address"]),
        chain.top_token_balances(row["address"]),
    )
    await context.bot.send_message(chat_id=chat_id, text=balance_message(eth_balance, tokens), parse_mode=ParseMode.HTML, reply_markup=quick_actions())
    await context.bot.send_message(chat_id=chat_id, text="Choose an action below ↓", reply_markup=MAIN_BUTTONS)


async def show_settings(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = db.get_settings(user_id)
    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            "⚙️ <b>Settings</b>\n"
            "━━━━━━━━━━━━━━━━\n"
            f"Slippage → <b>{Decimal(settings['slippage_bps']) / Decimal(100)}%</b>\n"
            f"Gas priority → <b>{esc(settings['gas_priority'])}</b>"
        ),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("0.1%", callback_data="slip_10"), InlineKeyboardButton("0.5%", callback_data="slip_50"), InlineKeyboardButton("1%", callback_data="slip_100")],
                [InlineKeyboardButton("Custom slippage", callback_data="slip_custom")],
                [InlineKeyboardButton("Slow", callback_data="gas_slow"), InlineKeyboardButton("Normal", callback_data="gas_normal"), InlineKeyboardButton("Fast", callback_data="gas_fast")],
            ]
        ),
    )
    await context.bot.send_message(chat_id=chat_id, text="Choose an action below ↓", reply_markup=MAIN_BUTTONS)


async def history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        row = require_wallet(update.effective_user.id)
        txs = await chain.history(row["address"])
        if not txs:
            await reply_text(update, "🧾 <b>History</b>\nNo Base transactions found yet.", parse_mode=ParseMode.HTML)
            return
        lines = ["🧾 <b>Last 10 Base transactions</b>", "━━━━━━━━━━━━━━━━"]
        for tx in txs:
            direction = "📥 IN" if tx.get("to", "").lower() == row["address"].lower() else "📤 OUT"
            lines.append(f"• {direction} → {fmt_eth(int(tx.get('value', '0')))} ETH\n  <code>{esc(tx.get('hash'))}</code>")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=quick_actions())
        await update.message.reply_text("Choose an action below ↓", reply_markup=MAIN_BUTTONS)
    except Exception as exc:
        await reply_text(update, f"❌ History failed\n{decode_revert_reason(exc)}")


async def export_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    require_wallet(user_id)
    settings = db.get_settings(user_id)
    if not settings["passphrase_hash"]:
        user_states[user_id] = {"flow": "set_passphrase"}
        await reply_text(update, "🔐 Set an export passphrase first. Send it now.")
        return
    user_states[user_id] = {"flow": "export"}
    await reply_text(update, "🔐 Send your export passphrase to view the encrypted mnemonic blob.")


async def settings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = db.get_settings(update.effective_user.id)
    await update.message.reply_text(
        "⚙️ <b>Settings</b>\n"
        "━━━━━━━━━━━━━━━━\n"
        f"Slippage → <b>{Decimal(settings['slippage_bps']) / Decimal(100)}%</b>\n"
        f"Gas priority → <b>{esc(settings['gas_priority'])}</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("0.1%", callback_data="slip_10"), InlineKeyboardButton("0.5%", callback_data="slip_50"), InlineKeyboardButton("1%", callback_data="slip_100")],
                [InlineKeyboardButton("Custom slippage", callback_data="slip_custom")],
                [InlineKeyboardButton("Slow", callback_data="gas_slow"), InlineKeyboardButton("Normal", callback_data="gas_normal"), InlineKeyboardButton("Fast", callback_data="gas_fast")],
            ]
        ),
    )
    await update.message.reply_text("Choose an action below ↓", reply_markup=MAIN_BUTTONS)


async def settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    data = query.data
    if data.startswith("slip_") and data != "slip_custom":
        bps = int(data.split("_", 1)[1])
        db.update_setting(user_id, "slippage_bps", bps)
        await query.edit_message_text(f"✅ Slippage set to {Decimal(bps) / Decimal(100)}%.")
    elif data == "slip_custom":
        user_states[user_id] = {"flow": "custom_slippage"}
        await query.edit_message_text("🎛 Send custom slippage percent, for example 0.3")
    elif data.startswith("gas_"):
        priority = data.split("_", 1)[1]
        db.update_setting(user_id, "gas_priority", priority)
        await query.edit_message_text(f"✅ Gas priority set to {priority}.")


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "✨ <b>Base Wallet Menu</b>\n"
        "━━━━━━━━━━━━━━━━\n"
        "💼 <b>Wallet</b> → address, QR, ETH balance\n"
        "💰 <b>Balance</b> → ETH + Base token balances\n"
        "📥 <b>Receive</b> → QR code and deposit address\n"
        "📤 <b>Send</b> → guided ETH or token transfer\n"
        "🔁 <b>Swap</b> → Uniswap V3 on Base\n"
        "🧾 <b>History</b> → latest Base transactions\n"
        "⚙️ <b>Settings</b> → slippage and gas speed\n\n"
        f"🪙 Swap symbols → <code>{esc(token_symbol_line())}</code>\n\n"
        "Tip: use the buttons below for the fastest flow.",
        parse_mode=ParseMode.HTML,
        reply_markup=MAIN_BUTTONS,
    )


async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    if await main_button_router(update, context):
        return
    state = user_states.get(user_id)
    if not state:
        return
    flow = state["flow"]
    text = update.message.text.strip()
    if flow == "set_passphrase":
        if len(text) < 8:
            await update.message.reply_text("🔐 Use at least 8 characters for the passphrase.")
            return
        db.update_setting(user_id, "passphrase_hash", hash_passphrase(text))
        user_states.pop(user_id, None)
        try:
            await update.message.delete()
        except Exception:
            pass
        await update.effective_chat.send_message("✅ Export passphrase saved.", reply_markup=MAIN_BUTTONS)
    elif flow == "import_wallet":
        user_states.pop(user_id, None)
        await finish_import(update, user_id, text)
    elif flow == "export":
        settings = db.get_settings(user_id)
        ok = settings["passphrase_hash"] and verify_passphrase(text, settings["passphrase_hash"])
        try:
            await update.message.delete()
        except Exception:
            pass
        user_states.pop(user_id, None)
        if not ok:
            await update.effective_chat.send_message("❌ Passphrase incorrect.", reply_markup=MAIN_BUTTONS)
            return
        encrypted = db.get_encrypted_mnemonic(user_id)
        await update.effective_chat.send_message(f"🔐 <b>Encrypted mnemonic</b>\n<code>{esc(encrypted)}</code>", parse_mode=ParseMode.HTML, reply_markup=MAIN_BUTTONS)
    elif flow == "custom_slippage":
        try:
            percent = parse_positive_decimal(text)
            if percent > Decimal("5"):
                raise ValueError("Custom slippage must be 5% or lower.")
            bps = int(percent * Decimal(100))
            db.update_setting(user_id, "slippage_bps", bps)
            user_states.pop(user_id, None)
            await update.message.reply_text(f"✅ Slippage set to {percent}%.", reply_markup=MAIN_BUTTONS)
        except Exception as exc:
            await update.message.reply_text(str(exc))
    elif flow == "swap":
        await continue_swap(update, context, state)
    elif flow == "send":
        await continue_send(update, context, state)
    elif flow == "send_v2":
        await continue_send_v2(update, context, state)


async def main_button_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    text = update.message.text.strip().lower()
    aliases = {
        "wallet": "wallet",
        "💼 wallet": "wallet",
        "balance": "balance",
        "💰 balance": "balance",
        "receive": "receive",
        "📥 receive": "receive",
        "send": "send",
        "📤 send": "send",
        "swap": "swap",
        "🔁 swap": "swap",
        "history": "history",
        "🧾 history": "history",
        "settings": "settings",
        "⚙️ settings": "settings",
        "⚙ settings": "settings",
        "help": "help",
        "✨ help": "help",
    }
    action = aliases.get(text)
    if not action:
        return False
    if action == "wallet":
        await wallet_cmd(update, context)
    elif action == "balance":
        await balance(update, context)
    elif action == "receive":
        await receive(update, context)
    elif action == "send":
        await send_cmd(update, context)
    elif action == "swap":
        await swap_cmd(update, context)
    elif action == "history":
        await history(update, context)
    elif action == "settings":
        await settings_cmd(update, context)
    elif action == "help":
        await help_cmd(update, context)
    return True


def main() -> None:
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise RuntimeError("BOT_TOKEN is not set")
    if not os.getenv("MASTER_KEY"):
        raise RuntimeError("MASTER_KEY is not set")
    db.init_db()
    app = Application.builder().token(token).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("import", import_wallet))
    app.add_handler(CommandHandler("wallet", wallet_cmd))
    app.add_handler(CommandHandler(["receive", "recieve"], receive))
    app.add_handler(CommandHandler(["balance", "balace"], balance))
    app.add_handler(CommandHandler("send", send_cmd))
    app.add_handler(CommandHandler("swap", swap_cmd))
    app.add_handler(CommandHandler("history", history))
    app.add_handler(CommandHandler("export", export_cmd))
    app.add_handler(CommandHandler("settings", settings_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CallbackQueryHandler(onboarding_callback, pattern="^onboard_"))
    app.add_handler(CallbackQueryHandler(send_v2_asset_callback, pattern="^sendv2_asset_"))
    app.add_handler(CallbackQueryHandler(send_v2_confirm_callback, pattern="^sendv2_(yes|no)$"))
    app.add_handler(CallbackQueryHandler(send_asset_callback, pattern="^sendasset_"))
    app.add_handler(CallbackQueryHandler(send_callback, pattern="^send_"))
    app.add_handler(CallbackQueryHandler(swap_callback, pattern="^swap_"))
    app.add_handler(CallbackQueryHandler(nav_callback, pattern="^nav_"))
    app.add_handler(CallbackQueryHandler(settings_callback, pattern="^(slip_|gas_)"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_router))
    log.info("Base wallet bot starting")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
