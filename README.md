# peewee-kingbase：Peewee 4.2.6 的 KingbaseES 独立插件

该包在**未修改的 Peewee 4.2.6** 上提供 MySQL、Oracle、SQL Server 三种兼容模式。应用只切换 `mode` 与连接配置；同一同步或异步通道内使用相同调用方式。同步驱动 `ksycopg2`、异步驱动 `asynckb` 由使用方分别安装；本仓库不包含 Peewee 源码、驱动源码或数据库凭据。

插件不修改 Peewee 源码，也不全局注册方言；应用通过下文的插件入口使用。

## 依赖与安装

| 用途 | 要求 |
| --- | --- |
| 框架 | Peewee **4.2.6**，`pyproject.toml` 固定此版本 |
| Python | 同步至少 3.8；异步至少 3.9（`asynckb` 要求） |
| 同步 | 单独安装的金仓 `ksycopg2` 和匹配的 `libkci` 客户端库 |
| 异步 | 单独安装的 `asynckb`；Peewee 异步桥接依赖 `greenlet` |

在同一 Python 环境安装框架、所需驱动和本插件。只使用同步功能时：

```bash
python -m pip install 'peewee==4.2.6'
python -m pip install ksycopg2
python -m pip install -e /path/to/peewee-kingbase-plugin
python -c "import peewee, ksycopg2, peewee_kingbase; print(peewee.__version__)"
```

`ksycopg2` 也可按[金仓 Python 驱动说明](https://docs.kingbase.com.cn/cn/KES-V9R2C13/application/client_interface/PYTHON/Ksycopg2/python-1/)安装与 Python、系统架构匹配的发行包；若导入时报缺少 `libkci`，按该说明配置客户端库搜索路径。

使用异步功能时，再安装 [`asynckb` 源码](https://github.com/198lma/asynckb)或其匹配的发行包，并安装插件的 `async` 可选依赖：

```bash
python -m pip install /path/to/asynckb
python -m pip install -e '/path/to/peewee-kingbase-plugin[async]'
python -c "import asynckb, greenlet, peewee_kingbase; print(asynckb.__version__)"
```

`/path/to/asynckb` 是取得源码后的本地目录；如已有发行包，也可将该命令中的路径换成实际包文件。`greenlet` 由插件的 `async` 可选依赖安装，用于 Peewee 异步模型桥接；数据库通信仍由 `asynckb` 完成。

插件依赖不会修改 `peewee.py`、`playhouse/migrate.py`、`playhouse/reflection.py` 或 `playhouse/db_url.py`。已安装的 `playhouse.db_url.connect()` 不会自动认识 `kingbase://`，请使用本包的 URL 入口。

插件从当前 Python 环境导入 `peewee` 和 `playhouse`，无需配置源码路径。

## 同步连接与模型

```python
from peewee import AutoField, TextField
from peewee_kingbase import create_database

db = create_database('appdb', mode='mysql', host='127.0.0.1', port=54323,
                     user='app_user', password='从安全配置读取')

class Item(db.Model):
    id = AutoField()
    name = TextField()

try:
    db.connect()
    db.create_tables([Item], safe=True)
    row = Item.create(name='one')
    assert Item.get_by_id(row.id).name == 'one'
finally:
    if not db.is_closed():
        db.close()
```

将 `mode` 改为 `oracle` 或 `sqlserver` 即选择对应方言。使用同步池时传 `pooled=True, max_connections=10`。首次物理连接会核对 `SHOW database_mode`；模式不匹配时抛出异常。端口和凭据按目标实例配置。

## 异步模型与事务

异步模型使用 Peewee `playhouse.pwasyncio` 的模型桥接与事务栈：

```python
from peewee import IntegerField, TextField
from peewee_kingbase import create_database

db = create_database('appdb', mode='oracle', async_=True, pool_size=10,
                     host='127.0.0.1', port=54324,
                     user='app_user', password='从安全配置读取')

class Item(db.Model):
    id = IntegerField(primary_key=True)
    name = TextField()

async def example():
    try:
        await db.acreate_tables([Item], safe=True)
        async with db.atomic():
            await Item.acreate(id=1, name='one')
            async with db.atomic():  # 内层使用保存点
                await Item.acreate(id=2, name='two')
        item = await Item.aget_by_id(1)
        assert item.name == 'one'
    finally:
        await db.close_pool()
```

异步数据库自带连接池，可调 `pool_size`、`pool_min_size` 和 `acquire_timeout`；不要同时传 `pooled=True`。应用用 `async with db.atomic()` 明确事务范围。

## URL、迁移、反射与模型生成

迁移、反射和 URL 各有插件入口：

```python
from peewee import TextField
from playhouse.migrate import migrate
from peewee_kingbase.migrate import migrator_for
from peewee_kingbase.reflection import introspect, generate_models
from peewee_kingbase.dataset import KingbaseDataSet
from peewee_kingbase.db_url import connect as connect_url
from peewee_kingbase.db_url import aconnect as aconnect_url

migrate(migrator_for(db).add_column('item', 'note', TextField(null=True)))
metadata = introspect(db)
models = generate_models(db)
dataset = KingbaseDataSet(db)

db2 = connect_url('kingbase://app_user:secret@127.0.0.1:54324/appdb?mode=oracle')
# 未写 mode 时，URL 入口临时建连并读取 SHOW database_mode 后选择方言。
# 异步应用使用 await aconnect_url(url)。
```

URL 中可用 `?mode=mysql|oracle|sqlserver` 或 `mode=` 参数显式选模式；未指定时，URL 工厂先建立短连接并读取 `SHOW database_mode`。探测或认证失败会抛出异常。显式模式也会在实际建连时校验。同步 URL 可使用 `?pooled=true`，异步 URL 返回自带池的数据库对象。若凭据含特殊字符，需进行 URL 百分号编码；生产环境不要将含密码的 URL 写入日志。

迁移可使用 Peewee 原版的 `migrate()` 执行器，但 `migrator_for()`、`introspect()`、`generate_models()` 应使用插件入口，才能选择金仓方言。DataSet 也应使用插件提供的 `KingbaseDataSet`。命令行模型生成入口为 `python -m peewee_kingbase.playhouse.pwiz --mode oracle --database appdb`，连接配置从 `KINGBASE_HOST`、`KINGBASE_ORACLE_PORT`、`KINGBASE_USER`、`KINGBASE_PASSWORD` 环境变量读取，生成的模型代码不嵌入密码。

## 实例配置

MySQL 模式的非空约束由实例严格模式保证，插件不默认设置 `sql_mode`。Oracle 空字符串遵循实例配置的原生语义。SQL Server 连接设置 `ARITHABORT ON`，用于表达式索引 DDL。请按应用的数据精度要求验证目标实例的日期字段配置。

## 测试

`tests/` 包含单测、三模式实例测试和回归脚本；运行实例测试前，按脚本要求配置数据库连接与测试账号。
