#!/usr/bin/env python3
"""把本机 dev 库布置成「共享卡插件已装、已授权、worker 就绪」的样子。

**为什么需要它**：阶段 1 要冻结 golden 基线 —— 同一份数据下，插件形态与
内化后的原生形态必须**逐字相同**。插件形态走的是宿主给插件的能力面
（``public_api.context_for``），那条路每次能力调用都要过一次
``require_plugin_access``：查 ``plugin_registry``、``plugin_user_access``，
还要 ``plugin_worker_runtime`` 里有一组同代、已领租约的 worker 行。

本机 dev 库不是用正规安装流程起来的（那要签名包 + supervisor 进程，
而 golden 只需要**算模型**，不需要 HTTP 服务），所以这里直接把这几张表
摆成「已就绪」的形状。

**幂等**：可以反复跑，每次都把同一批行改成同一副样子。

**只碰本机 dev 库**：连接串取自 ``app.core.config.settings``。
"""
from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

BACKEND_ROOT = os.environ.get("CWQ_BACKEND_ROOT")
if not BACKEND_ROOT:
    # 脚本在 ``tools/`` 下 —— 往上两级是仓库根，再进 ``backend``。
    # ``.env`` 是**相对 cwd** 读的，所以 chdir 到后端根目录。
    _here = os.path.dirname(os.path.abspath(__file__))
    BACKEND_ROOT = os.path.join(os.path.dirname(_here), "backend")
os.chdir(BACKEND_ROOT)
sys.path.insert(0, BACKEND_ROOT)

from sqlalchemy import create_engine, text  # noqa: E402
from app.core.config import settings  # noqa: E402

PLUGIN_ID = "com.cwq.sharedcard"
GENERATION = "devlocalgeneration0000000000000000000000000000000000000"
WORKER_ID = "dev-local-worker"
REVISION = "dev-local-1"
DIGEST = "0" * 64


def main() -> int:
    url = settings.database_url.replace("+psycopg", "")
    engine = create_engine(url)
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO plugin_registry (plugin_id, version, plugin_digest, manifest_version,
                desired_enabled, desired_revision, access_default, runtime_status, generation,
                error_code, error_message, migration_head, tables, manifest_metadata,
                archive_digest, backup_path, created_at, updated_at)
            VALUES (:pid, '2.9.12', :digest, 1, true, :rev, 'none', 'READY', :gen,
                '', '', '0004_owner', '[]'::jsonb, '{}'::jsonb, '', '', :now, :now)
            ON CONFLICT (plugin_id) DO UPDATE SET
                desired_enabled = true, desired_revision = :rev, runtime_status = 'READY',
                generation = :gen, deleted_at = NULL, updated_at = :now
        """), {"pid": PLUGIN_ID, "digest": DIGEST, "rev": REVISION, "gen": GENERATION,
              "now": now})

        conn.execute(text("""
            INSERT INTO plugin_cohort (id, generation, started_at, expected_workers)
            VALUES (1, :gen, :started, 1)
            ON CONFLICT (id) DO UPDATE SET generation = :gen, expected_workers = 1
        """), {"gen": GENERATION, "started": int(now.timestamp() * 1_000_000_000)})

        # 租约行：一行宿主 + 一行插件，**worker_id 必须相同**（屏障按它配对）。
        #
        # ``lease_at`` 放到**明天** —— 生产上 worker 每隔几十秒续一次租约，
        # 过期了就判「屏障未就绪」。dev 库里没有 worker 进程去续，租约
        # 会自然过期，golden 跑到一半就报「插件尚未就绪」。
        conn.execute(text("DELETE FROM plugin_worker_runtime WHERE worker_id = :wid"),
                     {"wid": WORKER_ID})
        lease = now + timedelta(days=1)
        for plugin_id, digest in (("", ""), (PLUGIN_ID, DIGEST)):
            conn.execute(text("""
                INSERT INTO plugin_worker_runtime (generation, worker_id, plugin_id,
                    plugin_digest, desired_revision, status, error_code, lease_at)
                VALUES (:gen, :wid, :pid, :digest, :rev, 'LOADED', '', :lease)
            """), {"gen": GENERATION, "wid": WORKER_ID, "pid": plugin_id,
                  "digest": digest, "rev": REVISION, "lease": lease, "now": now})

        conn.execute(text("""
            INSERT INTO plugin_user_access (plugin_id, user_id, grant_id, granted_by,
                granted_at, revoked_at)
            VALUES (:pid, 1, :gid, 1, :now, NULL)
            ON CONFLICT (plugin_id, user_id) DO UPDATE SET revoked_at = NULL
        """), {"pid": PLUGIN_ID, "gid": uuid.uuid4().hex[:32], "now": now})

    print(f"本机 dev 库已就绪：{PLUGIN_ID} 对 admin(user 1) 已授权，worker 屏障已满足。")
    print("（这是 dev 库的一次性布置，不改产品代码。）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
