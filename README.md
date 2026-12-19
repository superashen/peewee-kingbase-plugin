# peewee-kingbase：Peewee 4.2.6 的 KingbaseES 独立插件

该包在**未修改的 Peewee 4.2.6** 上提供 MySQL、Oracle、SQL Server 三种兼容模式。应用可显式指定 `mode`，也可在首次连接时识别实例模式；同一同步或异步通道内使用相同调用方式。同步驱动 `ksycopg2`、异步驱动 `asynckb` 由使用方分别安装；本仓库不包含 Peewee 源码、驱动源码或数据库凭据。

插件不修改 Peewee 源码，也不全局注册方言；插件核心入口位于 `peewee_kingbase/kingbase_peewee.py`，扩展入口与三模式方言位于 `peewee_kingbase/playhouse/`。应用通过下文的插件入口使用。

插件目录对应 Peewee 根目录和 `playhouse/` 扩展层：`kingbase_peewee.py` 提供核心数据库类导入，`kingbase_pwiz.py` 提供模型生成命令；`playhouse/kingbase_ext.py` 收口工厂与延迟模式识别，`kingbase_base.py` 负责公共驱动、模式校验、共用建表顺序与共用 JSON 方法，`dialects/` 分别承载 MySQL、Oracle、SQL Server 的方言实现。异步、同步池、URL、迁移、反射和 DataSet 分别位于 `playhouse/kingbase_*.py`。

数据库类的稳定入口是 `from peewee_kingbase import KingbaseDatabase, PooledKingbaseDatabase, AsyncKingbaseDatabase, create_database`。迁移、反射、DataSet、URL 的规范模块分别是 `peewee_kingbase.playhouse.kingbase_migrate`、`kingbase_reflection`、`kingbase_dataset`、`kingbase_db_url`；模型生成命令位于 `peewee_kingbase.kingbase_pwiz`。已发布的 `peewee_kingbase.migrate`、`.reflection`、`.dataset`、`.db_url` 顶层导入路径保留为同一实现模块的兼容别名，旧应用不必因目录调整修改导入。新代码请使用上述规范模块路径。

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

使用异步功能时，安装 [`asynckb` 源码](https://github.com/198lma/asynckb)。当前对照的公开源码提交为 [`747d17c`](https://github.com/198lma/asynckb/commit/747d17c0241da42fe3398bd0ec6d27602022986d)，包内版本号为 `0.31.0.post12`；版本号相同不代表源码提交相同，因此安装命令固定提交号：

```bash
python -m pip install 'git+https://github.com/198lma/asynckb.git@747d17c0241da42fe3398bd0ec6d27602022986d'
python -m pip install -e '/path/to/peewee-kingbase-plugin[async]'
python -c "import asynckb, greenlet, peewee_kingbase; print(asynckb.__version__)"
```

也可将第一条命令换成 `python -m pip install /path/to/asynckb`，安装已检出的对应源码。该公开提交尚不包含本地验证的空闲断线后池名额归还补丁，因此不能据此承诺该断线边界已修复。`greenlet` 由插件的 `async` 可选依赖安装，用于 Peewee 异步模型桥接；数据库通信仍由 `asynckb` 完成。

以下连接示例从 `KINGBASE_USER`、`KINGBASE_PASSWORD` 环境变量读取账号和密码；实例地址、端口和库名按实际部署替换。公开仓库可通过上述 HTTPS 地址获取驱动源码，数据库认证仍需使用目标实例的有效账号。

插件依赖不会修改 `peewee.py`、`playhouse/migrate.py`、`playhouse/reflection.py` 或 `playhouse/db_url.py`。默认使用本包的 URL 入口；如需通过原生 `playhouse.db_url.connect()` 打开金仓 URL，可由应用显式调用 `peewee_kingbase.playhouse.kingbase_db_url.register_database()` 注册。

插件从当前 Python 环境导入 `peewee` 和 `playhouse`，无需配置源码路径。

## 同步连接与模型

```python
import os
from peewee import AutoField, TextField
from peewee_kingbase import create_database

db = create_database('appdb', mode='mysql', host='127.0.0.1', port=54323,
                     user=os.environ['KINGBASE_USER'],
                     password=os.environ['KINGBASE_PASSWORD'])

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

也可使用与 Peewee 数据库类相同的构造方式，省略模式并在首次连接时自动识别：

```python
import os
from peewee_kingbase import KingbaseDatabase, PooledKingbaseDatabase

db = KingbaseDatabase('appdb', host='127.0.0.1', port=54323,
                      user=os.environ['KINGBASE_USER'],
                      password=os.environ['KINGBASE_PASSWORD'])
pool = PooledKingbaseDatabase('appdb', max_connections=10,
                              host='127.0.0.1', port=54323,
                              user=os.environ['KINGBASE_USER'],
                              password=os.environ['KINGBASE_PASSWORD'])
db.connect()  # 同步探测实例模式；随后模型查询与建表按该模式执行。
```

这两个构造器也接受 `mode='mysql'`、`'oracle'` 或 `'sqlserver'`。显式指定时，构造对象无需联网即可编译 SQL；首次物理连接仍校验实例实际模式。省略 `mode` 时，模型可以先定义，但在首次连接前调用 `query.sql()` 会抛出 `ModeNotResolvedError`，不会猜测方言。通过 `db.Model` 定义的模型执行和建表会先连接并识别模式。需要在离线环境编译 SQL 时，请显式指定模式。

定义模型时推荐继承 `db.Model`，以便模型在创建时取得当前模式的建表规则。普通 Peewee `Model` 配 `Meta.database = db` 也可使用：省略模式的 `KingbaseDatabase` 在首次 `db.connect()` 识别模式后，会为此前定义的模型安装对应 Schema，直接 `Model.create_table()` 无须额外 `bind()`。显式指定模式的通用类或 `create_database()` 工厂返回的具体类，在普通模型上直接调用 `Model.create_table()` 前应执行 Peewee 标准的 `db.bind([Parent, Child])`；或者通过 `db.create_tables([Parent, Child])` 建表。这确保外键与唯一约束采用插件的 Schema 顺序。三模式已分别以普通模型完成外键和唯一约束的实库验证。同步通用类也支持 Peewee 的 `with db.connection_context():` 连接生命周期。

同步池归还连接时会回滚尚未结束的事务；临时表则属于物理会话，池复用该连接时仍可见。使用临时表后请显式删除，或用 `manual_close()` 丢弃该物理连接。

使用 Peewee 的键值表扩展时，请通过 `from peewee_kingbase import KingbaseKeyValue` 构造。原版 `playhouse.kv.KeyValue` 按数据库类是否继承 PostgreSQL 选择写入路径；插件方言是独立的平级子类，专用入口会为 Oracle 和 SQL Server 选择带明确冲突键的写入路径。

## 异步模型与事务

异步模型使用 Peewee `playhouse.pwasyncio` 的模型桥接与事务栈：

```python
import os
from peewee import IntegerField, TextField
from peewee_kingbase import create_database

db = create_database('appdb', mode='oracle', async_=True, pool_size=10,
                     host='127.0.0.1', port=54324,
                     user=os.environ['KINGBASE_USER'],
                     password=os.environ['KINGBASE_PASSWORD'])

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

异步通用类也保留 Peewee 的 `aconnect()`、模型方法和事务调用方式：

```python
import os
from peewee_kingbase import AsyncKingbaseDatabase

adb = AsyncKingbaseDatabase('appdb', host='127.0.0.1', port=54324,
                            user=os.environ['KINGBASE_USER'],
                            password=os.environ['KINGBASE_PASSWORD'])

async def connect_example():
    await adb.aconnect()  # 首次 await 时探测；构造阶段不进行网络操作。
    await adb.close_pool()
```

异步通用类同样支持显式 `mode=` 以便离线编译 SQL。未指定模式时，首次 `aconnect()`、异步模型操作、`async with adb.atomic()` 或 `iterate()` 会先完成探测，探测失败则保持未解析状态。

异步数据库自带连接池，可调 `pool_size`、`pool_min_size` 和 `acquire_timeout`；不要同时传 `pooled=True`。应用用 `async with db.atomic()` 明确事务范围。
`connect_timeout` 只控制建连，`command_timeout` 控制单条命令；`ssl`、`direct_tls`、`statement_cache_size` 和 `server_settings` 等受 `asynckb` 支持的连接参数会传给驱动。`isolation_level='SERIALIZABLE'` 等有效隔离级别会在每次从池中借出连接时设置；不支持的参数会报错。

MySQL 模式保留 Peewee 的 `replace()` / `replace_many()`。Oracle 和 SQL Server 模式遵循 Peewee PostgreSQL 方言的冲突处理契约：不支持 `REPLACE`，调用 `replace()`、`replace_many()` 或 `on_conflict('REPLACE')` 会抛出 `ValueError`。需要冲突时更新或忽略，可使用标准 `on_conflict()`：

```python
Item.insert(code='A', name='new').on_conflict(
    conflict_target=[Item.code], preserve=[Item.name]).execute()
Item.insert(code='A', name='other').on_conflict(
    action='ignore', conflict_target=[Item.code]).execute()
```

这两种模式走 Peewee 的 `INSERT ... ON CONFLICT ... DO UPDATE / DO NOTHING` 路径，可继续使用 `returning()`。更新是原行更新，不等同于 MySQL `REPLACE` 的删旧插新。

## URL、迁移、反射与模型生成

迁移、反射和 URL 各有插件入口：

```python
from peewee import TextField
from playhouse.migrate import migrate
from peewee_kingbase.playhouse.kingbase_migrate import KingbaseMigrator, SchemaMigrator
from peewee_kingbase.playhouse.kingbase_reflection import Introspector, generate_models
from peewee_kingbase.playhouse.kingbase_dataset import DataSet
from peewee_kingbase.playhouse.kingbase_db_url import connect as connect_url
from peewee_kingbase.playhouse.kingbase_db_url import aconnect as aconnect_url
from urllib.parse import quote
import os

migrator = SchemaMigrator.from_database(db)
migrate(migrator.add_column('item', 'note', TextField(null=True)))
# 也可直接使用 KingbaseMigrator(db)，返回当前模式的迁移器。
direct_migrator = KingbaseMigrator(db)
metadata = Introspector.from_database(db).introspect()
models = generate_models(db)
dataset = DataSet(db)  # 也支持 DataSet(url) 和 DataSet(url=url)。

user = quote(os.environ['KINGBASE_USER'], safe='')
password = quote(os.environ['KINGBASE_PASSWORD'], safe='')
url = f'kingbase://{user}:{password}@127.0.0.1:54324/appdb?mode=oracle'
db2 = connect_url(url)
# 未写 mode 时，URL 入口临时建连并读取 SHOW database_mode 后选择方言。
# 异步应用使用 await aconnect_url(url)。
```

如需沿用 Peewee 原生的同步 URL 工厂，在应用启动时显式注册一次：

```python
import os
from urllib.parse import quote
from playhouse.db_url import connect
from peewee_kingbase.playhouse.kingbase_db_url import register_database

register_database()  # 注册 kingbase:// 和 kingbase+pool://；重复调用安全。
user = quote(os.environ['KINGBASE_USER'], safe='')
password = quote(os.environ['KINGBASE_PASSWORD'], safe='')
url = f'kingbase://{user}:{password}@127.0.0.1:54324/appdb?mode=oracle'
db = connect(url, unquote_user=True, unquote_password=True)
pool_url = url.replace('kingbase://', 'kingbase+pool://', 1) + '&max_connections=10'
pool = connect(pool_url, unquote_user=True, unquote_password=True)
```

原生工厂也接受 `kingbase://...?pooled=true`；未写 `mode` 时返回延迟识别模式的数据库对象，首次建连时探测。注册只影响当前进程，若 scheme 已被其他代码占用会报错，不静默覆盖；明确需要替换时才传 `replace=True`。URL 用户名或密码经过百分号编码时，原生 `connect()` 需传 `unquote_user=True, unquote_password=True`。异步 URL 继续使用插件的 `await aconnect_url(url)`。

URL 中可用 `?mode=mysql|oracle|sqlserver` 或 `mode=` 参数显式选模式。插件自有的 `connect_url()/aconnect_url()` 在未指定模式时先建立短连接并读取 `SHOW database_mode`；原生同步 `playhouse.db_url.connect()` 则在首次实际建连时探测。探测或认证失败会抛出异常，显式模式也会在实际建连时校验。同步 URL 可使用 `?pooled=true`，异步 URL 返回自带池的数据库对象。若凭据含特殊字符，需进行 URL 百分号编码；生产环境不要将含密码的 URL 写入日志。

迁移可使用 Peewee 原版的 `migrate()` 执行器；迁移器、反射器与 DataSet 则从插件导入同名类，保持 `SchemaMigrator.from_database(db)`、`Introspector.from_database(db)`、`DataSet(db/url)` 的调用方式。`KingbaseMigrator(db)` 是直接构造入口，返回 MySQL、Oracle 或 SQL Server 模式对应的具体迁移器；现有 `migrator_for()`、`introspect()`、`generate_models()`、`KingbaseDataSet` 和 `create_database()` 继续可用。通用类省略模式时，迁移与反射入口会先同步探测并连接；异步通用类需先 `await aconnect()`。命令行模型生成入口为 `python -m peewee_kingbase.kingbase_pwiz --mode oracle --database appdb`，连接配置从 `KINGBASE_HOST`、`KINGBASE_ORACLE_PORT`、`KINGBASE_USER`、`KINGBASE_PASSWORD` 环境变量读取，生成的模型代码不嵌入密码。

## 实例配置

MySQL 模式的非空约束由实例严格模式保证，插件不默认设置 `sql_mode`。Oracle 空字符串遵循实例配置的原生语义。SQL Server 连接设置 `ARITHABORT ON`，用于表达式索引 DDL。请按应用的数据精度要求验证目标实例的日期字段配置。

## 测试

`tests/` 包含单测、三模式实例测试和回归脚本；运行实例测试前，按脚本要求配置数据库连接与测试账号。
