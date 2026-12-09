"""Explicitly replace only the Python service's current-mode catalog."""

import asyncio

from redis.asyncio import Redis

from .config import Settings
from .data import RedisRepository, import_catalog


async def main():
    settings = Settings.from_env()
    products, source = import_catalog(settings)
    async with Redis.from_url(settings.redis_url, decode_responses=True,
                              socket_connect_timeout=2, socket_timeout=5) as redis:
        repository = RedisRepository(redis, settings)
        await redis.delete(repository.key("catalog"))
        await repository.put_products(products)
    print(f"已导入 {len(products)} 个商品，来源：{source}。请重启 Python 服务以更新目录快照。")


if __name__ == "__main__":
    asyncio.run(main())
