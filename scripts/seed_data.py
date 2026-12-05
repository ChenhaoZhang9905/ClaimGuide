# scripts/seed_data.py
# 执行：python scripts/seed_data.py
# 用途：灌入 ClaimGuide 本地开发测试账号（按角色区分）

import asyncio
import uuid

import asyncpg
from passlib.context import CryptContext

from backend.config import get_settings

s = get_settings()
DB_DSN = (
    f"postgresql://{s.db_user}:{s.db_password}"
    f"@{s.db_host}:{s.db_port}"
    f"/{s.db_name}"
)
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
TENANT_ID = "tenant_default"


async def seed_users():
    """灌入 5 个测试账号（已存在则跳过）。"""
    conn = await asyncpg.connect(DB_DSN)
    print("✅ 数据库连接成功，开始灌入测试账号...")
    try:
        users = [
            {"username": "admin",       "email": "admin@claimguide.local",
             "pwd": "Admin@123456",     "role": "admin"},
            {"username": "adjuster01",  "email": "adjuster01@claimguide.local",
             "pwd": "Adjuster@123456",  "role": "adjuster"},
            {"username": "supervisor01", "email": "supervisor01@claimguide.local",
             "pwd": "Supervisor@123456", "role": "supervisor"},
            {"username": "claimant01",  "email": "claimant01@claimguide.local",
             "pwd": "Claimant@123456",  "role": "claimant"},
            {"username": "claimant02",  "email": "claimant02@claimguide.local",
             "pwd": "Claimant@123456",  "role": "claimant"},
        ]
        for u in users:
            await conn.execute(
                """
                INSERT INTO users (id, tenant_id, username, email, password_hash, role)
                VALUES ($1, $2, $3, $4, $5, $6)
                ON CONFLICT (tenant_id, email) DO NOTHING
                """,
                str(uuid.uuid4()), TENANT_ID, u["username"], u["email"],
                pwd_context.hash(u["pwd"]),
                u["role"],
            )
        print(f"✅ 测试账号灌入完成（{len(users)} 个，已存在则跳过）：")
        print("   admin@claimguide.local       / Admin@123456       （管理员）")
        print("   adjuster01@claimguide.local  / Adjuster@123456    （核赔员）")
        print("   supervisor01@claimguide.local/ Supervisor@123456  （主管）")
        print("   claimant01@claimguide.local  / Claimant@123456    （报案人）")
        print("   claimant02@claimguide.local  / Claimant@123456    （报案人）")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(seed_users())
