# P0 历史迁移

日常启动通过 Alembic 升级。如果旧库仍缺少 P0 收尾时的列或表，先保留原库，再对一份 SQLite 备份设置 `DB_PATH`，使用 P0 的迁移脚本补齐历史结构。

```sh
cd backend
python utils/legacy_migrations/run_migrations.py
python -m alembic upgrade head
```

脚本包含旧版本的数据和表转换。确认内容和迁移结果后再使用迁移后的副本。
