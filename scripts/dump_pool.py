"""Dump the raw Poolstation /devices/<id> response for every pool on an account.

Usage, from the repo root (credentials stay in your shell):

    POOLSTATION_EMAIL=you@example.com POOLSTATION_PASSWORD='...' \
      .venv/bin/python scripts/dump_pool.py > pool_info.json

If the account asks for a 2FA code, the script exits and tells you; run it again
with POOLSTATION_CODE=<code from the e-mail> added.

The token never reaches the output: only the pool JSON is printed, and the
`alias` plus every relay/input name stay as-is so you can review them before
sharing the file.
"""

import asyncio
import json
import logging
import os
import sys

import aiohttp
from pypoolstation import (
    POOL_INFO_URL,
    Account,
    Pool,
    TwoFactorAuthRequiredException,
)

# pypoolstation logs the token at DEBUG through the root logger; keep it quiet.
logging.basicConfig(level=logging.WARNING)


async def main() -> int:
    email = os.environ["POOLSTATION_EMAIL"]
    password = os.environ["POOLSTATION_PASSWORD"]
    code = os.environ.get("POOLSTATION_CODE", "")

    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
        account = Account(
            session,
            username=email,
            password=password,
            logger=logging.getLogger("dump"),
        )
        try:
            await account.login(login_code=code)
        except TwoFactorAuthRequiredException:
            print(
                "2FA required: re-run with POOLSTATION_CODE=<the code you received>",
                file=sys.stderr,
            )
            return 2

        pools = await Pool.get_all_pools(session, account=account)
        out = []
        for pool in pools:
            info = await pool.post(POOL_INFO_URL + str(pool.id))
            out.append({"id": pool.id, "info": info})

    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
