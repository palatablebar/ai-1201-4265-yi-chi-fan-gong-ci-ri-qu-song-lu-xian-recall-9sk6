> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 义齿返工次日取送路线召回

义齿加工所调度员用它处理义齿返工取送交接单，输出冻单后可承诺的取送路线。加工所临时停收后冻结原路线。

## 终端演示

```sh
PYTHONPATH=src python3 -m dentroute demo
python3 -m unittest -v
PYTHONPATH=src python3 -m dentroute seed
PYTHONPATH=src python3 -m dentroute promise-handoff sample_data/request.json
PYTHONPATH=src python3 -m dentroute status
```

`demo` 在临时库跑完初始发布、增量、降级、回滚和复查。`seed`、`publish`、`promise-handoff` 与 `status` 则共享 `--db` 所指的 SQLite 台账，进程重启可继续使用。首次样本发布的预期版本为 0；同一个导入命令可以重复执行。

## 本机 API

```sh
docker compose up -d --build --wait
docker compose exec -T app python3 -m dentroute seed
curl -s http://127.0.0.1:18364/healthz
curl -s http://127.0.0.1:18364/routes
curl -s http://127.0.0.1:18364/api/promise-handoff \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer dentroute-replay-local' \
  --data-binary @sample_data/request.json
docker compose down
```

如需更换本机监听端口，启动 Compose 时设置 `HTTP_PORT`。CLI 可用 `--db` 指定台账位置。

`sample_data/prosthesis_dispatch.json` 保存可重放的台账变更和查询请求。服务应答包含发布版本、各模块所用配置、结果和降级原因。业务字段见 [接口与数据契约](docs/SPEC.md)，业务规则与单独的回归测试见 [规则和回归索引](docs/DEPTH.md)。
