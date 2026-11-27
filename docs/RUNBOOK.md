# NIGHT SURVEY运行手册

更换班次或复算派单时使用。先确认 `/health` 返回 `ok`，再检查以下入口和凭证中的 `run_id`。

| 文档或路由 | 用途 |
|---|---|
| `sample_data/lane_samples_sample.json` | 同时提供拟合、校准、回放和当班的样例 |
| `GET /api/linebeads/overview` | 默认额度和样例处置 |
| `POST /api/linebeads/run` | 用 `capacity` 和 `strategy` 调整派单，也可同时提供 `records` 与 `as_of` |
| `GET /api/linebeads/stages/<环节>` | 样例的分环节核对，可传相同额度、策略 |

导入 JSON 对象时 `records` 为 1–2500 条单据，`as_of` 为整数工日；默认第 96 日。额度接受 1–60，策略接受 `balanced` 或 `focus`。入站异常保留于第一环节。整批缺少成熟窗口时响应 422 并给出原因。

```sh
docker compose exec -T app python -m linebeads.entry evaluate --input sample_data/lane_samples_sample.json --capacity 9
```

在网页筛选单号、作业区或原因，点击结果中的单号查看完整字段与处置证据。下载 JSON 可检视结果、对照原始资料摘要和模型特征版本。

## 换仪互认凭证

夜测回放环节可签发换仪互认凭证，核对新仪读数能否替旧仪派工：

| 路由或命令 | 用途 |
|---|---|
| `POST /api/linebeads/credentials` | 提交 `pairs`（同期同路段双仪实测）与 `orders`，签发或重放凭证 |
| `GET /api/linebeads/credentials/<stamp>` | 按凭证号查互认范围与实际派工结果 |
| `GET /api/linebeads/credentials` | 列出现有凭证（同批重跑不新增） |
| `GET /api/linebeads/recognition-sample` | 双仪样例批次 |

```sh
docker compose exec -T app python -m linebeads.entry evaluate \
  --input sample_data/instrument_recognition_sample.json
```

拟合与校准路段必须分离；缺本类路面校准证据则该类不互认。换算误差会改变谁出车时，受影响单转 `人工判读`，其余单重排；双仪任一份实测触发 `WET_LOW_LIGHT` 即整批停派。
