# peewee-kingbase：Peewee 4.2.6 的 KingbaseES 独立插件

该包在**未修改的 Peewee 4.2.6** 上提供 MySQL、Oracle、SQL Server 三种兼容模式。应用只切换 `mode` 与连接配置；同一同步或异步通道内使用相同调用方式。同步驱动 `ksycopg2`、异步驱动 `asynckb` 由使用方分别安装；本仓库不包含 Peewee 源码、驱动源码或数据库凭据。

当前版本为 `0.1.0.dev0`，用于适配验证和审查。插件不会修改或全局注册到 Peewee 的源码模块；应用应使用下文列出的插件入口。

## 依赖与安装

| 用途 | 要求 |
| --- | --- |
| 框架 | Peewee **4.2.6**，`pyproject.toml` 固定此版本 |
| Python | 3.8 或更新版本 |
| 同步 | 单独安装的金仓 `ksycopg2` 和匹配的 `libkci` 客户端库 |
| 异步 | 单独安装的 `asynckb` 和 `greenlet` |

先在同一 Python 环境安装 Peewee 4.2.6 和所需驱动，再安装本插件。可以通过本地 Peewee 4.2.6 源码或匹配的发行包安装框架。驱动按其平台和 Python 版本从相应发布渠道获取，不要将驱动目录复制到本仓库。

```bash
python -m pip install /path/to/peewee-4.2.6
# 按驱动发布方说明，另行安装 ksycopg2；异步使用者再安装 asynckb、greenlet。
python -m pip install --no-deps -e /path/to/peewee-kingbase-plugin
python -c "import peewee; print(peewee.__version__, peewee.__file__)"
python -c "import peewee_kingbase; print(peewee_kingbase.__file__)"
```

`--no-deps` 适用于框架和驱动已由项目环境统一管理的情况；它本身不会安装依赖。若使用 PyPI 中匹配的框架版本，也可先执行 `python -m pip install 'peewee==4.2.6'`。

插件依赖不会修改 `peewee.py`、`playhouse/migrate.py`、`playhouse/reflection.py` 或 `playhouse/db_url.py`。已安装的 `playhouse.db_url.connect()` 不会自动认识 `kingbase://`，请使用本包的 URL 入口。

插件不保存或读取固定的 Peewee 源码路径。运行时，Python 从当前环境导入 `peewee` 和 `playhouse`；`PEEWEE_CLEAN_SOURCE` 只供测试脚本核对导入路径，不是插件运行参数。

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

将 `mode` 改为 `oracle` 或 `sqlserver` 即选择对应方言。使用同步池时传 `pooled=True, max_connections=10`。`create_database()` 构造对象时不建连；首次物理连接执行 `SHOW database_mode`，模式不匹配时抛出异常。示例端口是本地测试配置，部署时应按目标实例填写。不要把真实密码写入源码或提交到 Git。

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

## 验证与交付边界

不接数据库的边界单测可以这样运行：

```bash
PEEWEE_CLEAN_SOURCE=/path/to/unmodified-peewee-4.2.6 \
PYTHONPATH=/path/to/unmodified-peewee-4.2.6:$PWD \
python -m unittest discover -s tests -p 'test_plugin_pending_units.py' -v
```

三模式实例冒烟脚本为 `tests/smoke_clean_peewee.py`。它需要 `PEEWEE_CLEAN_SOURCE`、`KINGBASE_DB`、`KINGBASE_HOST`、`KINGBASE_USER`、`KINGBASE_PASSWORD` 和三个 `KINGBASE_<MODE>_PORT` 环境变量；每个模式也可单独用 `KINGBASE_<MODE>_DB/HOST/USER/PASSWORD` 覆盖通用值。脚本核对当前导入的是未修改的 Peewee 源码，并创建、清理随机命名测试表。请用有建表和删表权限的专用测试账号执行。

官方测试运行器 `tests/run_official_plugin_suite.py` 依赖测试机上的金仓客户端路径和数据库管理权限，是环境专用回归脚本，并非普通应用安装步骤。三模式官方原始全量均存在失败和错误，适用性筛选结果需要与原始结果分开解读：

| 模式与运行口径 | 总数 | 通过 | 失败 | 错误 | 跳过 |
| --- | ---: | ---: | ---: | ---: | ---: |
| MySQL 原始官方全量 | 1,665 | 1,400 | 43 | 74 | 148 |
| MySQL 插件入口与适用性复测 | 1,665 | 1,467 | 3 | 4 | 191 |
| Oracle 原始官方全量 | 1,665 | 1,509 | 5 | 6 | 145 |
| Oracle 插件入口与适用性复测 | 1,665 | 1,514 | 0 | 0 | 151 |
| SQL Server 原始官方全量 | 1,665 | 1,471 | 8 | 41 | 145 |
| SQL Server 插件入口与适用性复测 | 1,665 | 1,505 | 0 | 0 | 160 |

复测中按模式适用性跳过的项目不计通过；两类运行结果不能互相替代。上表仅为本机验证摘要，逐项运行记录和分析文档留存在本地，不随插件源码发布。

当前已知边界：MySQL 非空约束依赖实例严格配置，插件不会默认设置 `sql_mode`；日期微秒精度尚未承诺六位保真；Oracle 空字符串遵循实例原生语义；默认不提供自动重连，也不强制改写结果列名。SQL Server 连接设置 `ARITHABORT ON`，用于已验证的表达式索引 DDL。Windows 平台尚未完成验证。上述边界以外的能力需要先在目标实例做专项测试。

仓库内 `peewee_kingbase/dialects/` 放三模式方言，`peewee_kingbase/playhouse/` 放异步、池、迁移、反射、DataSet 与模型生成扩展；`tests/` 放单测、三模式专项及回归运行器。Peewee 上游源码、数据库驱动和实例配置分别由其原项目或部署环境管理。

三模式共享 Schema、迁移、反射及 MERGE 的实现位于 `peewee_kingbase/dialects/` 和 `peewee_kingbase/playhouse/`；相应定向测试脚本为 `tests/regression_inheritance.py`、`tests/regression_delivery_boundaries.py`。
