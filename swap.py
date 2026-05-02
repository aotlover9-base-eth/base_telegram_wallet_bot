import time
from dataclasses import dataclass
from decimal import Decimal

from eth_account import Account
from web3 import Web3

from chain import CHAIN_ID, ERC20_ABI, WETH, chain


ROUTER = Web3.to_checksum_address("0x2626664c2603336E57B271c5C0b26F421741e481")
QUOTER = Web3.to_checksum_address("0x3d4e44Eb1374240CE5F1B871ab261CD16335B76a")
ETH_SENTINELS = {"ETH", "NATIVE", "BASEETH"}
BASE_TOKENS = {
    "WETH": "0x4200000000000000000000000000000000000006",
    "USDC": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
    "USDBC": "0xd9aAEc86B65D86f6A7B5B1b0c42FFA531710b6CA",
    "DAI": "0x50c5725949A6F0c72E6C4a641F24049A917DB0Cb",
    "CBETH": "0x2Ae3F1Ec7F1F5012CFEab0185bfc7aa3cf0DEc22",
    "CBBTC": "0xcbB7C0000aB88B473b1f5aFD9ef808440eed33Bf",
    "EURC": "0x60a3e35CC302BFA44cB288BC5a4F316Fdb1ADB42",
    "AERO": "0x940181a94A35A4569E4529A3CDfB74e38FD98631",
    "DEGEN": "0x4ed4E862860beD7a9570b96d89aF5E1B0Efefed",
    "BRETT": "0x532f27101965dd16442E59d40670FaF5eBB142E4",
}

QUOTER_ABI = [
    {
        "inputs": [
            {
                "components": [
                    {"internalType": "address", "name": "tokenIn", "type": "address"},
                    {"internalType": "address", "name": "tokenOut", "type": "address"},
                    {"internalType": "uint256", "name": "amountIn", "type": "uint256"},
                    {"internalType": "uint24", "name": "fee", "type": "uint24"},
                    {"internalType": "uint160", "name": "sqrtPriceLimitX96", "type": "uint160"},
                ],
                "internalType": "struct IQuoterV2.QuoteExactInputSingleParams",
                "name": "params",
                "type": "tuple",
            }
        ],
        "name": "quoteExactInputSingle",
        "outputs": [
            {"internalType": "uint256", "name": "amountOut", "type": "uint256"},
            {"internalType": "uint160", "name": "sqrtPriceX96After", "type": "uint160"},
            {"internalType": "uint32", "name": "initializedTicksCrossed", "type": "uint32"},
            {"internalType": "uint256", "name": "gasEstimate", "type": "uint256"},
        ],
        "stateMutability": "nonpayable",
        "type": "function",
    }
]

ROUTER_ABI = [
    {
        "inputs": [
            {
                "components": [
                    {"internalType": "address", "name": "tokenIn", "type": "address"},
                    {"internalType": "address", "name": "tokenOut", "type": "address"},
                    {"internalType": "uint24", "name": "fee", "type": "uint24"},
                    {"internalType": "address", "name": "recipient", "type": "address"},
                    {"internalType": "uint256", "name": "amountIn", "type": "uint256"},
                    {"internalType": "uint256", "name": "amountOutMinimum", "type": "uint256"},
                    {"internalType": "uint160", "name": "sqrtPriceLimitX96", "type": "uint160"},
                ],
                "internalType": "struct IV3SwapRouter.ExactInputSingleParams",
                "name": "params",
                "type": "tuple",
            }
        ],
        "name": "exactInputSingle",
        "outputs": [{"internalType": "uint256", "name": "amountOut", "type": "uint256"}],
        "stateMutability": "payable",
        "type": "function",
    },
    {
        "inputs": [],
        "name": "refundETH",
        "outputs": [],
        "stateMutability": "payable",
        "type": "function",
    },
    {
        "inputs": [
            {"internalType": "uint256", "name": "amountMinimum", "type": "uint256"},
            {"internalType": "address", "name": "recipient", "type": "address"},
        ],
        "name": "unwrapWETH9",
        "outputs": [],
        "stateMutability": "payable",
        "type": "function",
    },
    {
        "inputs": [{"internalType": "bytes[]", "name": "data", "type": "bytes[]"}],
        "name": "multicall",
        "outputs": [{"internalType": "bytes[]", "name": "results", "type": "bytes[]"}],
        "stateMutability": "payable",
        "type": "function",
    },
    {
        "inputs": [
            {"internalType": "uint256", "name": "deadline", "type": "uint256"},
            {"internalType": "bytes[]", "name": "data", "type": "bytes[]"},
        ],
        "name": "multicall",
        "outputs": [{"internalType": "bytes[]", "name": "results", "type": "bytes[]"}],
        "stateMutability": "payable",
        "type": "function",
    },
]


@dataclass(frozen=True)
class SwapQuote:
    token_in: str
    token_out: str
    amount_in: int
    amount_out: int
    amount_out_min: int
    fee: int
    gas_estimate: int
    token_out_symbol: str
    token_out_decimals: int
    gas_usd: Decimal
    price_impact: Decimal
    input_is_eth: bool
    output_is_eth: bool


def normalize_token(token: str) -> tuple[str, bool]:
    value = token.strip()
    symbol = value.upper()
    if symbol in ETH_SENTINELS:
        return WETH, True
    if symbol in BASE_TOKENS:
        return Web3.to_checksum_address(BASE_TOKENS[symbol]), False
    return chain.w3.to_checksum_address(value), False


async def token_decimals(token: str) -> int:
    contract = chain.w3.eth.contract(address=token, abi=ERC20_ABI)
    return int(await chain.rpc(contract.functions.decimals().call))


async def token_symbol(token: str, is_eth: bool = False) -> str:
    if is_eth:
        return "ETH"
    contract = chain.w3.eth.contract(address=token, abi=ERC20_ABI)
    return str(await chain.rpc(contract.functions.symbol().call))


async def quote_swap(token_in_text: str, token_out_text: str, amount: Decimal, slippage_bps: int) -> SwapQuote:
    token_in, input_is_eth = normalize_token(token_in_text)
    token_out, output_is_eth = normalize_token(token_out_text)
    input_decimals = 18 if input_is_eth else await token_decimals(token_in)
    output_decimals = 18 if output_is_eth else await token_decimals(token_out)
    amount_in = int(amount * (Decimal(10) ** input_decimals))
    quoter = chain.w3.eth.contract(address=QUOTER, abi=QUOTER_ABI)
    last_error: Exception | None = None
    for fee in (500, 3000, 10000):
        try:
            result = await chain.rpc(
                quoter.functions.quoteExactInputSingle((token_in, token_out, amount_in, fee, 0)).call
            )
            amount_out, _, _, gas_estimate = result
            amount_out_min = int(Decimal(amount_out) * (Decimal(10_000 - slippage_bps) / Decimal(10_000)))
            eth_price = await chain.eth_usd_price()
            fees = await chain.gas_fees("normal")
            gas_usd = (Decimal(int(gas_estimate) * fees["maxFeePerGas"]) / Decimal(10**18)) * eth_price
            return SwapQuote(
                token_in=token_in,
                token_out=token_out,
                amount_in=amount_in,
                amount_out=int(amount_out),
                amount_out_min=amount_out_min,
                fee=fee,
                gas_estimate=int(gas_estimate),
                token_out_symbol=await token_symbol(token_out, output_is_eth),
                token_out_decimals=output_decimals,
                gas_usd=gas_usd,
                price_impact=Decimal("0"),
                input_is_eth=input_is_eth,
                output_is_eth=output_is_eth,
            )
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f"No liquid Uniswap V3 pool found or quote failed: {last_error}")


async def ensure_allowance(private_key: str, token: str, amount: int, priority: str) -> str | None:
    account = Account.from_key(private_key)
    contract = chain.w3.eth.contract(address=token, abi=ERC20_ABI)
    allowance = int(await chain.rpc(contract.functions.allowance(account.address, ROUTER).call))
    if allowance >= amount:
        return None
    fees = await chain.gas_fees(priority)
    tx = contract.functions.approve(ROUTER, amount).build_transaction(
        {
            "chainId": CHAIN_ID,
            "from": account.address,
            "nonce": await chain.rpc(chain.w3.eth.get_transaction_count, account.address),
            **fees,
        }
    )
    tx["gas"] = int(await chain.rpc(chain.w3.eth.estimate_gas, tx))
    signed = account.sign_transaction(tx)
    tx_hash = await chain.rpc(chain.w3.eth.send_raw_transaction, signed.rawTransaction)
    await chain.wait_receipt(tx_hash.hex())
    return tx_hash.hex()


async def execute_swap(private_key: str, quote: SwapQuote, priority: str) -> tuple[str | None, str]:
    account = Account.from_key(private_key)
    approve_hash = None
    if not quote.input_is_eth:
        approve_hash = await ensure_allowance(private_key, quote.token_in, quote.amount_in, priority)
    router = chain.w3.eth.contract(address=ROUTER, abi=ROUTER_ABI)
    params = (
        quote.token_in,
        quote.token_out,
        quote.fee,
        account.address if not quote.output_is_eth else ROUTER,
        quote.amount_in,
        quote.amount_out_min,
        0,
    )
    deadline = int(time.time()) + 60
    swap_call = router.functions.exactInputSingle(params)
    data = [swap_call._encode_transaction_data()]
    if quote.output_is_eth:
        data.append(router.functions.unwrapWETH9(quote.amount_out_min, account.address)._encode_transaction_data())
    if quote.input_is_eth:
        data.append(router.functions.refundETH()._encode_transaction_data())
    tx = router.functions.multicall(deadline, data).build_transaction
    fees = await chain.gas_fees(priority)
    built = tx(
        {
            "chainId": CHAIN_ID,
            "from": account.address,
            "value": quote.amount_in if quote.input_is_eth else 0,
            "nonce": await chain.rpc(chain.w3.eth.get_transaction_count, account.address),
            **fees,
        }
    )
    built["gas"] = int(await chain.rpc(chain.w3.eth.estimate_gas, built))
    signed = account.sign_transaction(built)
    tx_hash = await chain.rpc(chain.w3.eth.send_raw_transaction, signed.rawTransaction)
    await chain.wait_receipt(tx_hash.hex())
    return approve_hash, tx_hash.hex()
