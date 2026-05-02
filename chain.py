import asyncio
import os
import time
from decimal import Decimal
from typing import Any

import requests
from eth_account import Account
from web3 import Web3
from web3.exceptions import ContractLogicError

from utils import decode_revert_reason, fmt_token


CHAIN_ID = 8453
PRIMARY_RPC = "https://mainnet.base.org"
FALLBACK_RPC = "https://base.llamarpc.com"
WETH = Web3.to_checksum_address("0x4200000000000000000000000000000000000006")
POPULAR_BASE_TOKENS = {
    "WETH": {"address": "0x4200000000000000000000000000000000000006", "decimals": 18},
    "USDC": {"address": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "decimals": 6},
    "USDBC": {"address": "0xd9aAEc86B65D86f6A7B5B1b0c42FFA531710b6CA", "decimals": 6},
    "DAI": {"address": "0x50c5725949A6F0c72E6C4a641F24049A917DB0Cb", "decimals": 18},
    "CBETH": {"address": "0x2Ae3F1Ec7F1F5012CFEab0185bfc7aa3cf0DEc22", "decimals": 18},
    "CBBTC": {"address": "0xcbB7C0000aB88B473b1f5aFD9ef808440eed33Bf", "decimals": 8},
    "EURC": {"address": "0x60a3e35CC302BFA44cB288BC5a4F316Fdb1ADB42", "decimals": 6},
    "AERO": {"address": "0x940181a94A35A4569E4529A3CDfB74e38FD98631", "decimals": 18},
    "DEGEN": {"address": "0x4ed4E862860beD7a9570b96d89aF5E1B0Efefed", "decimals": 18},
    "BRETT": {"address": "0x532f27101965dd16442E59d40670FaF5eBB142E4", "decimals": 18},
}

ERC20_ABI = [
    {
        "constant": True,
        "inputs": [{"name": "owner", "type": "address"}, {"name": "spender", "type": "address"}],
        "name": "allowance",
        "outputs": [{"name": "", "type": "uint256"}],
        "type": "function",
    },
    {
        "constant": False,
        "inputs": [{"name": "spender", "type": "address"}, {"name": "amount", "type": "uint256"}],
        "name": "approve",
        "outputs": [{"name": "", "type": "bool"}],
        "type": "function",
    },
    {
        "constant": True,
        "inputs": [{"name": "account", "type": "address"}],
        "name": "balanceOf",
        "outputs": [{"name": "", "type": "uint256"}],
        "type": "function",
    },
    {
        "constant": True,
        "inputs": [],
        "name": "decimals",
        "outputs": [{"name": "", "type": "uint8"}],
        "type": "function",
    },
    {
        "constant": True,
        "inputs": [],
        "name": "symbol",
        "outputs": [{"name": "", "type": "string"}],
        "type": "function",
    },
    {
        "constant": False,
        "inputs": [
            {"name": "to", "type": "address"},
            {"name": "amount", "type": "uint256"},
        ],
        "name": "transfer",
        "outputs": [{"name": "", "type": "bool"}],
        "type": "function",
    },
]


class ChainClient:
    def __init__(self) -> None:
        primary = os.getenv("BASE_RPC_URL") or PRIMARY_RPC
        self.urls = [primary, FALLBACK_RPC] if primary != FALLBACK_RPC else [primary]
        self.index = 0
        self.timeout = float(os.getenv("BASE_RPC_TIMEOUT", "6"))
        self.read_attempts = int(os.getenv("BASE_RPC_READ_ATTEMPTS", "2"))
        self._cache: dict[tuple, tuple[float, Any]] = {}
        self.w3 = self._provider(self.urls[self.index])

    def _provider(self, url: str) -> Web3:
        return Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": self.timeout}))

    def _switch_provider(self) -> None:
        if len(self.urls) > 1:
            self.index = (self.index + 1) % len(self.urls)
            self.w3 = self._provider(self.urls[self.index])

    async def rpc(self, fn, *args, attempts: int | None = None, **kwargs):
        last_exc: Exception | None = None
        max_attempts = attempts or self.read_attempts
        for attempt in range(max_attempts):
            try:
                return await asyncio.to_thread(fn, *args, **kwargs)
            except Exception as exc:
                last_exc = exc
                if attempt < max_attempts - 1:
                    self._switch_provider()
                    await asyncio.sleep(0.25 * (2**attempt))
        raise last_exc or RuntimeError("RPC call failed")

    def _cached(self, key: tuple, ttl: float) -> Any | None:
        cached = self._cache.get(key)
        if not cached:
            return None
        expires_at, value = cached
        if expires_at <= time.time():
            self._cache.pop(key, None)
            return None
        return value

    def _remember(self, key: tuple, value: Any, ttl: float) -> Any:
        self._cache[key] = (time.time() + ttl, value)
        return value

    async def gas_fees(self, priority: str = "normal") -> dict[str, int]:
        latest = await self.rpc(self.w3.eth.get_block, "latest")
        base_fee = int(latest.get("baseFeePerGas", self.w3.to_wei(0.03, "gwei")))
        tips = {
            "slow": self.w3.to_wei(0.001, "gwei"),
            "normal": self.w3.to_wei(0.01, "gwei"),
            "fast": self.w3.to_wei(0.05, "gwei"),
        }
        tip = int(tips.get(priority, tips["normal"]))
        return {"maxPriorityFeePerGas": tip, "maxFeePerGas": (base_fee * 2) + tip}

    async def eth_balance(self, address: str) -> int:
        key = ("eth_balance", address.lower())
        cached = self._cached(key, 12)
        if cached is not None:
            return int(cached)
        return int(self._remember(key, await self.rpc(self.w3.eth.get_balance, address), 12))

    async def send_eth(self, private_key: str, to_address: str, amount_eth: Decimal, priority: str = "normal") -> str:
        account = Account.from_key(private_key)
        amount_wei = self.w3.to_wei(amount_eth, "ether")
        balance = await self.eth_balance(account.address)
        fees = await self.gas_fees(priority)
        tx = {
            "chainId": CHAIN_ID,
            "from": account.address,
            "to": to_address,
            "value": amount_wei,
            "nonce": await self.rpc(self.w3.eth.get_transaction_count, account.address),
            **fees,
        }
        tx["gas"] = int(await self.rpc(self.w3.eth.estimate_gas, tx))
        if amount_wei + (tx["gas"] * tx["maxFeePerGas"]) > balance:
            raise ValueError("Amount exceeds wallet balance after estimated gas.")
        signed = account.sign_transaction(tx)
        tx_hash = await self.rpc(self.w3.eth.send_raw_transaction, signed.rawTransaction)
        return tx_hash.hex()

    async def send_token(self, private_key: str, token: str, to_address: str, amount_raw: int, priority: str = "normal") -> str:
        account = Account.from_key(private_key)
        contract = self.w3.eth.contract(address=token, abi=ERC20_ABI)
        balance = await self.token_balance(token, account.address)
        if amount_raw > balance:
            raise ValueError("Amount exceeds token balance.")
        fees = await self.gas_fees(priority)
        tx = contract.functions.transfer(to_address, amount_raw).build_transaction(
            {
                "chainId": CHAIN_ID,
                "from": account.address,
                "nonce": await self.rpc(self.w3.eth.get_transaction_count, account.address),
                **fees,
            }
        )
        tx["gas"] = int(await self.rpc(self.w3.eth.estimate_gas, tx))
        signed = account.sign_transaction(tx)
        tx_hash = await self.rpc(self.w3.eth.send_raw_transaction, signed.rawTransaction)
        return tx_hash.hex()

    async def token_metadata(self, token: str) -> tuple[str, int]:
        key = ("token_metadata", token.lower())
        cached = self._cached(key, 3600)
        if cached is not None:
            return cached
        contract = self.w3.eth.contract(address=token, abi=ERC20_ABI)
        symbol, decimals = await asyncio.gather(
            self.rpc(contract.functions.symbol().call),
            self.rpc(contract.functions.decimals().call),
        )
        return self._remember(key, (str(symbol), int(decimals)), 3600)

    async def token_balance(self, token: str, owner: str) -> int:
        key = ("token_balance", token.lower(), owner.lower())
        cached = self._cached(key, 12)
        if cached is not None:
            return int(cached)
        contract = self.w3.eth.contract(address=token, abi=ERC20_ABI)
        return int(self._remember(key, await self.rpc(contract.functions.balanceOf(owner).call), 12))

    async def popular_token_balances(self, address: str) -> list[dict[str, Any]]:
        key = ("popular_token_balances", address.lower())
        cached = self._cached(key, 12)
        if cached is not None:
            return cached

        async def read_one(symbol: str, token: dict[str, Any]) -> dict[str, Any] | None:
            try:
                checksum = self.w3.to_checksum_address(token["address"])
                raw = await self.token_balance(checksum, address)
                if raw == 0:
                    return None
                decimals = int(token["decimals"])
                return {
                    "address": checksum,
                    "symbol": symbol,
                    "raw": raw,
                    "decimals": decimals,
                    "balance": fmt_token(raw, decimals),
                }
            except Exception:
                return None

        results = await asyncio.gather(
            *(read_one(symbol, token) for symbol, token in POPULAR_BASE_TOKENS.items())
        )
        return self._remember(key, [item for item in results if item], 12)

    async def top_token_balances(self, address: str) -> list[dict[str, Any]]:
        held = await self.popular_token_balances(address)
        if os.getenv("ENABLE_FULL_TOKEN_SCAN", "").lower() not in {"1", "true", "yes"}:
            return held[:10]
        seen = {item["address"].lower() for item in held}
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "alchemy_getTokenBalances",
            "params": [address, "erc20"],
        }
        try:
            response = await asyncio.to_thread(requests.post, self.urls[self.index], json=payload, timeout=self.timeout)
            data = response.json()
            balances = data.get("result", {}).get("tokenBalances", [])
        except Exception:
            return held[:10]
        for item in balances:
            raw_hex = item.get("tokenBalance")
            token_address = item.get("contractAddress")
            if not raw_hex or int(raw_hex, 16) == 0 or not token_address:
                continue
            try:
                checksum = self.w3.to_checksum_address(token_address)
                if checksum.lower() in seen:
                    continue
                symbol, decimals = await self.token_metadata(checksum)
                raw = int(raw_hex, 16)
                held.append({"address": checksum, "symbol": symbol, "raw": raw, "decimals": decimals, "balance": fmt_token(raw, decimals)})
                seen.add(checksum.lower())
            except Exception:
                continue
            if len(held) >= 10:
                break
        return held

    async def eth_usd_price(self) -> Decimal:
        try:
            response = await asyncio.to_thread(
                requests.get,
                "https://api.coingecko.com/api/v3/simple/price",
                params={"ids": "ethereum", "vs_currencies": "usd"},
                timeout=6,
            )
            return Decimal(str(response.json()["ethereum"]["usd"]))
        except Exception:
            return Decimal("0")

    async def history(self, address: str) -> list[dict[str, str]]:
        api_key = os.getenv("BASESCAN_API_KEY", "")
        if not api_key:
            return []
        params = {
            "module": "account",
            "action": "txlist",
            "address": address,
            "startblock": 0,
            "endblock": 99999999,
            "page": 1,
            "offset": 10,
            "sort": "desc",
            "apikey": api_key,
        }
        response = await asyncio.to_thread(requests.get, "https://api.basescan.org/api", params=params, timeout=8)
        data = response.json()
        if data.get("status") != "1":
            return []
        return data.get("result", [])[:10]

    async def wait_receipt(self, tx_hash: str) -> Any:
        receipt = await self.rpc(self.w3.eth.wait_for_transaction_receipt, tx_hash, timeout=180)
        if receipt.status != 1:
            raise ContractLogicError(f"Transaction reverted: {tx_hash}")
        return receipt


chain = ChainClient()
