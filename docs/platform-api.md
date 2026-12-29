# 九鼎平台 REST API 参考

本文档汇总 jrun 依赖的九鼎平台 REST API，是相关模块（以及未来新增接口调用）的
权威参考；正文以平台抓包与实测结果为准，接口参数、响应形状和踩坑记录都写在这里。

维护约定：平台接口变动时先更新本文档，再改 `jiuding/rest.py` / `api.py` 等相关代码；
代码里新增任何平台接口调用，也必须回填本文档（包括文末的对照表）。CLAUDE.md 将此列为强制规则。


### 代码分层

- `jrun/jiuding/` —— 九鼎平台的**原始接口层**，不含 jrun 业务逻辑：
  - `jiuding/rest.py`（`JiudingRest`）：认证（AK/SK 换 Token、凭据来源）、HTTP
    请求，以及**每个 REST 接口一个薄方法**（传入 body 和项目/项目集/集群/可用区
    上下文，原样返回响应）：`exchange_token`、`get_userinfo`、
    `projsets_select_joined`、`queue_select`、`job_select`、`shared_queue_list`、
    `shared_queue_job_count`、`shared_queue_config`、`experiment_create`、
    `experiment_select`、`experiment_update`、`experiment_delete`、
    `approval_ownership_tree`、`job_snapshots_select`；以及 `paging()` /
    `paginate()`。
  - `jiuding/enums.py`：平台枚举值（任务状态码、调度策略、队列类别、镜像区域、
    存储目录类型/访问模式）。
- `jrun/api.py`（`PlatformAPI(JiudingRest)`）—— 基于原始接口的 jrun 逻辑：
  projset 遍历、名称→ID 解析、共享队列名额、排队任务数、空卡解析、建实验 body、
  实验查询/更新、审批事项树、单 job 查询与起任务。
- `jrun/platform.py`（`PlatformClient`）—— 组合 `PlatformAPI`，负责实验文档 /
  config 工作集 / 起任务 / 公共池 `approvalInfo`；对外只抛 `PlatformError`。

> 2026-12 起 jrun **不再依赖 airsctl**：实验查询走 `experiment/select`，工作集更新走
> `PUT /experiment/{id}`，起任务走「创建 JOB」，job 状态走 `job/select`，
> 停止/归档走 `job/cancel`、`job/archive`（见第 15、16 节）。

新增平台接口时：原始调用加到 `jiuding/rest.py`，业务逻辑加到 `api.py`，并更新
本文档（包括末尾的对照表）。

## 通用说明

### Base URL

- 统一入口：`https://platform-multi.baai.ac.cn`（jrun 代码使用的域名，
  `jiuding/rest.py` 中的 `PLATFORM_API_BASE`，可用环境变量 `JRUN_API_BASE` 覆盖）
- 各集群前端入口（如 `http://platform-dx6.baai.ac.cn` 大兴）只是域名不同，
  接口路径完全一致。本文档所有路径均省略 host。

### 认证方式

两种认证头，按接口要求使用：

1. **AK/SK 签名认证**：仅用于 `/api/v1/users/token/exchange`，换取访问 Token。
2. **Token 认证**：其余所有接口，请求头 `AIRS-Token: <token>`。

Token 有效期默认 7200 秒（2 小时），过期需重新换取。

### 通用请求头

除 `AIRS-Token` 外，projset 级接口通常还需要（header 名大小写不敏感，
不同文档/抓包中写作 `Airs-Proj-id` 或 `AIRS-Proj-ID`，均可用）：

| Header | 说明 |
|---|---|
| `AIRS-Proj-ID` | 项目 ID |
| `AIRS-Projset-ID` | 项目集 ID |
| `AIRS-Cluster-ID` | 集群 ID（部分接口需要） |
| `AIRS-Zone-ID` | 可用区 ID（部分接口需要） |
| `X-Request-Id` | jrun 为每笔 HTTP 调用生成的 `uuid4().hex`，仅用于排障（见下节）；平台忽略或记录均可 |

注意：`queue/select`、`job/select`、`job-snapshots/select` 等接口是 projset
作用域的，不传 projset 上下文会返回 403（`job/select` 已实测确认；
`experiment/delete` 按抓包认证头推断同样需要）。

`job/select` 的过滤行为按 `Airs-Projset-id` 头切换（2026-12-03 实测，manager
账号）：带头时只返回该项目集的任务；**不带头时返回所有项目集**的任务。共享池的
FIFO 是全平台的，所以 `PlatformAPI.shared_waiting()` 读等待任务行时故意
不带 projset 上下文，才能和 `allProjsets: true` 的计数口径一致。

### 超时与请求追踪

`JiudingRest` 的每一笔请求都带 `X-Request-Id`（32 位十六进制），超时或任何传输层
失败时，报错信息会带上这个 id，可以直接交给平台运维去网关日志里查这一笔调用：

```
Error: POST /api/v1/job/cancel failed: timed out after 30s waiting for a response
(elapsed 30.0s); quote this request id to platform ops [request-id: 6f1c0a9d...]
```

- **一次 HTTP 调用一个 id**：`job`（创建）、`job/cancel`、`job/archive` 的请求体
  `header.trace.id` 与其他接口的 HTTP `X-Request-Id` 是同一个值（见 §14/§15）。
  token 换发、`paginate` 分页、placement 的多队列 fan-out 都是各算一笔，所以一条
  命令可能产生多个 id；报错里只有失败那一笔。
- **超时时长**：默认 30 秒，可用环境变量 `JRUN_HTTP_TIMEOUT`（秒，正数）覆盖；
  非数字或 `<= 0` 会直接报错而不是悄悄回落。它是单次 socket 操作（连接、每次读）
  的上限，不是整笔调用的总预算。
- **错误分类**：连接阶段超时、读响应阶段超时、连接被拒/域名解析失败、连接中途
  断开是四种不同的文案，不会都退化成一句 `timed out`。

### 分页约定

列表类接口统一使用：

```json
{"paging": {"page": 1, "pageSize": 100, "sort": "", "order": ""}}
```

响应中带 `paging.total`，jrun 在 `job_snapshots_all` 中按页拉取直到
某页不足 `pageSize`。

---


## 1. AK/SK 换取 Token

- **路径**：`POST /api/v1/users/token/exchange`
- **认证**：HMAC-SHA256 签名（无 Token）

### 签名算法

```
CanonicalRequest      = "POST" + "\n" + "/api/v1/users/token/exchange" + "\n" + Timestamp
CanonicalRequestHash  = Hex(SHA256(CanonicalRequest))
StringToSign          = "AIRS-HMAC-SHA256" + "\n" + Timestamp + "\n" + CanonicalRequestHash
Signature             = Hex(HMAC-SHA256(SK, StringToSign))
```

- 时间戳格式：ISO 8601 UTC，如 `20260514T055649Z`，签名后 **5 分钟内有效**。
- 实现参考：`jiuding/rest.py` 的 `compute_signature()`。

### 请求头

| Header | 示例 |
|---|---|
| `Authorization` | `AIRS-HMAC-SHA256 Credential=ak-xxx, Signature=abc123...` |
| `X-Airs-Date` | `20260514T055649Z` |

### 响应

```json
{
  "token": "DBL0xg5YQ4SR3D9bpT4Y...",
  "expiresIn": "7200",
  "userId": "310419076713283592",
  "alias": "yzh"
}
```

### 常见错误

| 错误信息 | 原因 | 解决方法 |
|---|---|---|
| `invalid authorization header` | Authorization 头格式错误 | 检查格式 `AIRS-HMAC-SHA256 Credential=xxx, Signature=xxx` |
| `timestamp expired` | 时间戳超过 5 分钟 | 同步客户端时间，重新生成签名 |
| `signature verification failed` | 签名计算错误 | 检查 SK 与签名算法 |
| `invalid access key` | AK 不存在或已删除 | 检查 AK |
| `access key is disabled` | AK 已被禁用 | 联系管理员启用 |
| `user has been disabled` | 用户账号已被禁用 | 联系管理员解除 |

---

## 2. 获取当前用户信息

- **路径**：`GET /api/v1/users/token/userinfo`
- **认证**：`AIRS-Token`

jrun 用途：`create_experiment` 前取 `creatorId`（必填的 int64 proto 字段，
服务端不会从 token 推导）；`PlatformAPI.whoami()`（`jrun whoami`）归一化身份信息；
远程提交服务（`docs/remote-service.md`）用**调用者自己的 token**调用本接口验证身份。

响应（外层包 `code`/`data`）：

```json
{
  "code": "...",
  "data": {
    "id": "310419076713283592",
    "realName": "张三",
    "alias": "zhangsan",
    "email": "...", "region": "...", "status": 1
  }
}
```

2026-11-27 实测（正常可用的账号）：`status` 为 `0`（上面示例中的 `1` 未必表示正常），
另有 `identityType`（如 `"院内"`）、`disabledTime`（未停用时为 `"0"`）、
`disabledOperatorId` 等字段。jrun 以 `disabledTime` 为空或 `"0"` 判定账号可用
（`whoami()["active"]`），不依赖 `status` 的取值含义。无效 token 返回 HTTP 401
`unauthenticated: invalid token: unable to identify user`。

---

## 3. 获取账号加入的项目集

- **路径**：`POST /api/v1/projsets/select-joined`
- **认证**：`AIRS-Token`

Body：

```json
{"paging": {"order": "", "page": 1, "pageSize": 100, "sort": "", "total": 0}}
```

响应 `items[]`，每项的 `projsetInfo` 为项目集对象（含 `id`、`name`）。

jrun 用途：为 projset 作用域接口（`queue/select`、`job-snapshots/select`）
补全 projset 上下文 —— 未显式指定 projset 时遍历所有已加入的 projset。

---


## 4. 获取队列详情

URL：https://platform\-multi\.baai\.ac\.cn/api/v1/queue/select

方法：POST

Header：

|AIRS\-Token||用户Token|
|---|---|---|
|Airs\-Proj\-id|b121aae3\-2198\-4c91\-9e72\-355aa5a0e050|项目ID|
|Airs\-Projset\-id|a8b8f665\-03ed\-4d6a\-9b2e\-2cb236a59d83|项目集ID|
|AIRS\-Cluster\-ID|7ca8c76a\-0974\-4a69\-a232\-44e4de9254af|集群ID|
|AIRS\-Zone\-ID|da27a37a\-ef05\-4972\-873b\-97dc96e62688|可用区ID|

Body：

```JSON
{
    "paging": {
        "order": "",
        "page": 1,
        "pageSize": 100,
        "sort": "",
        "total": 0
    },
    "queueId": "ef1017d7-59ad-4f00-9cac-a21bdf677973",  // 队列ID
    "projId": "b121aae3-2198-4c91-9e72-355aa5a0e050",    // 项目ID
    "projsetId": "a8b8f665-03ed-4d6a-9b2e-2cb236a59d83"    // 项目集ID
}
```

Response

```JSON
{
    "paging": {
        "pageSize": 100,
        "page": 1,
        "total": 1
    },
    "queueSummaryInfos": [
        {
            "id": "ef1017d7-59ad-4f00-9cac-a21bdf677973",
            "name": "jiuding_airs1_h100",
            "description": "",
            "creatorName": "梁东伟",
            "createdTime": "1787297608190",
            "quotaDetail": **null**,
            "jobInfos": [],
            "quotaId": "8273b556-2773-4ba3-8bef-a1bcdfdcd0c3",
            "users": [
                "319833289021988894",
                "319833543272300643"
            ],
            "creatorId": "319833900178219057",
            "projsetId": "a8b8f665-03ed-4d6a-9b2e-2cb236a59d83",
            "projId": "b121aae3-2198-4c91-9e72-355aa5a0e050",
            "projsetName": "jiuding",
            "projName": "jiuding_airs1",
            "quotaDetailList": [
                {
                    "clusterName": "",
                    "resourceDetail": {
                        "acceleratorModel": "J1_ADV_H1-SXM4-80GB",
                        "acceleratorCount": 8,
                        "cpuCores": 160,
                        "memGib": 1800,
                        "sharedMemGib": 0,
                        "acceleratorResourceName": "",
                        "rdmaSharedCount": 0,
                        "fbMemGib": "0",
                        "cpuModel": "",
                        "acceleratorMemGib": 0
                    },
                    "quotaId": "8273b556-2773-4ba3-8bef-a1bcdfdcd0c3",
                    "replica": 0,
                    "priority": "high"
                }
            ],
            "usedQuota": {
                "computing": {
                    "J1_ADV_H1-SXM4-80GB": {
                        "total": {
                            "high": 8
                        },
                        "used": {}
                    },
                    "cpu": {
                        "total": {
                            "high": 160
                        },
                        "used": {}
                    },
                    "memory": {
                        "total": {
                            "high": 1800
                        },
                        "used": {}
                    }
                },
                "name": "",
                "id": "",
                "computingMap": {
                    "J1_ADV_H1-SXM4-80GB": {
                        "total": {
                            "high": {
                                "acceleratorCount": 8,
                                "cpu": 160,
                                "memory": 1800
                            }
                        },
                        "used": {}
                    }
                }
            },
            "requireNodeLabel": [
                "online"
            ],
            "labels": {},
            "zoneId": "0922cfc7-8710-4c6d-9660-c9dd448ad1ac",
            "clusterId": "cb363735-bf90-47c3-9d7f-49f4965cbb27",
            "quotaInfoList": [
                {
                    "clusterId": "cb363735-bf90-47c3-9d7f-49f4965cbb27",
                    "zoneQuotaInfoList": [
                        {
                            "zoneId": "0922cfc7-8710-4c6d-9660-c9dd448ad1ac",
                            "quotaMetaList": [
                                {
                                    "clusterName": "",
                                    "resourceDetail": {
**                                        "acceleratorModel": "J1_ADV_H1-SXM4-80GB",**
**                                        "acceleratorCount": 8,**
**                                        "cpuCores": 160,**
**                                        "memGib": 1800,**
                                        "sharedMemGib": 0,
                                        "acceleratorResourceName": "",
                                        "rdmaSharedCount": 0,
                                        "fbMemGib": "0",
                                        "cpuModel": "",
                                        "acceleratorMemGib": 0
                                    },
                                    "quotaId": "8273b556-2773-4ba3-8bef-a1bcdfdcd0c3",
                                    "replica": 0,
                                    "priority": "high"
                                }
                            ],
                            "volumeQuota": **null**,
                            "zoneName": "sz2-calc1-zonea",
                            "zoneDisplayName": "可用区A"
                        }
                    ],
                    "clusterName": "sz2-calc1",
                    "clusterDisplayName": "北京上庄"
                }
            ],
            "queueType": "QUEUE_TYPE_DEFAULT",
            "scheduleStrategy": 2,
            "status": "QUEUE_STATUS_ACTIVE"
        }
    ]
}
```

### 按优先级的配额与占用（`usedQuota.computing`）

`usedQuota.computing.<卡型>` 的 `total` / `used` 都是按任务优先级（`high` / `medium` / `low`）
拆开的 map。`low` 是**可抢占**任务：它不占队列的配额、不计入使用量，类似共享池的闲时模式，
排队时也不挡后面提交的任务（2026-12-15 与平台 PM/工程确认）。实测例子，专属队列
`baai-safety_research_yybu-private`：

```JSON
"NVIDIA_A100-SXM4-40GB": {"total": {"high": 56, "medium": 0}, "used": {"high": 53, "low": 4}}
```

那 4 张卡是一个 `priority: low`、状态 Scheduling 的任务。旧版 jrun 把所有优先级的 `used` 加起来，
显示 TOTAL 56 / USED 57 / FREE -1。现在 `PlatformAPI.queue_free_resources()` 计算时
TOTAL = 各优先级 `total` 之和，USED = 除 `low` 外各优先级 `used` 之和，FREE = TOTAL − USED（这个队列是
56 / 53 / 3）；计入的优先级本身超用时 FREE 仍会是负数，原样显示。专属队列的排队数（WAITING /
WAIT_CARDS 和 auto 落位的 FIFO 判断）同样不算 `priority: low` 的 Pending 任务
（`PlatformAPI.dedicated_waiting_jobs()`）。


## 5. 获取队列下 job 详情

URL：https://platform\-multi\.baai\.ac\.cn/api/v1/job/select

方法：POST

Header：

|AIRS\-Token||用户Token|
|---|---|---|
|Airs\-Proj\-id|b121aae3\-2198\-4c91\-9e72\-355aa5a0e050|项目ID|
|Airs\-Projset\-id|a8b8f665\-03ed\-4d6a\-9b2e\-2cb236a59d83|项目集ID|
|AIRS\-Cluster\-ID|7ca8c76a\-0974\-4a69\-a232\-44e4de9254af|集群ID|
|AIRS\-Zone\-ID|da27a37a\-ef05\-4972\-873b\-97dc96e62688|可用区ID|

Body：

```JSON
{
    "paging": {
        "page": 1,
        "pageSize": 10,
        "sort": "",
        "order": ""
    },
    "queueId": "ef1017d7-59ad-4f00-9cac-a21bdf677973",
    "experimentType": 1,
    "job_state": [
        0,
        1,
        5,
        6
    ],
    "extendHeader": {
        "AIRS-Projset-ID": "a8b8f665-03ed-4d6a-9b2e-2cb236a59d83",
        "AIRS-Proj-ID": "b121aae3-2198-4c91-9e72-355aa5a0e050"
    }
}
```

Response

```SQL
{
    "paging": {
        "pageSize": 10,
        "page": 1,
        "total": 2
    },
    "jobInfos": [
        {
            "id": "ad8d3c9d-a005-42eb-b4b7-31e34baeda14",
            "status": "Running",
            "createdTime": "1788362902921",
            "creatorName": "王宁",
            "enqueueTime": "1788362903545",
            "endTime": "0",
            "imageRegion": "PUBLIC",
            "basicImage": "harbor.platform.baai-inner.ac.cn/library/vllm:v0.9.0.3",
            "trainFrame": "PyTorch",
            "duration": "0",
            "dataset": {
                "types": 0,
                "items": [],
                "rootPath": ""
            },
            "workPath": "",
            "restartPolicy": "Never",
            "gitPrefix": "",
            "gitBranch": "",
            "gitCommit": "",
            "code": "",
            "command": "sleep 1440000000000000000",
            "hyperParameter": {},
            "queueName": "tech-platform_research_queue-dev",
            "priority": "medium",
            "roleInfos": [
                {
                    "name": "Master",
                    "replicas": 1,
                    "resourceRequestDetail": {
                        "acceleratorModel": "NVIDIA_A100-SXM4-40GB",
                        "acceleratorCount": 8,
                        "cpuCores": 180,
                        "memGib": 760,
                        "sharedMemGib": 380,
                        "acceleratorResourceName": "nvidia.com/gpu",
                        "rdmaSharedCount": 8,
                        "fbMemGib": "0",
                        "cpuModel": "",
                        "acceleratorMemGib": 0
                    },
                    "extraLabelInfo": {},
                    "resourceRegion": "ACCELERATOR_SUITE"
                }
            ],
            "creatorId": "319832889170591804",
            "podInfos": [],
            "quotaId": "4b4007d1-4cb6-40e4-86d1-43ee14167703",
            "queueId": "d357ad08-4c85-471e-9df4-4f8b30066fcb",
            "extraLabelInfo": {},
            "codePackageName": "",
            "projsetId": "11b84cbb-c624-49be-8cd0-149ed5328df2",
            "projId": "cf31e2de-9584-421a-9621-ba812da07bca",
            "projsetName": "tech-platform",
            "projName": "tech-platform_research",
            "events": [],
            "experimentName": "vllm1",
            "experimentType": 1,
            "podGroup": {},
            "experimentId": "f665672b-05c9-4d22-af59-d26cff75df62",
            "slotsPerWorker": 0,
            "slaWaitingTime": "",
            "jobOrigin": "JOB_ORIGIN_PORTAL",
            "profilerInfo": {
                "enabled": false,
                "level": "typical",
                "envs": {},
                "storages": []
            },
            "modelVersionId": "",
            "modelVersionIdItems": [],
            "showId": "ad8d3c9d-a005-42eb-b4b7-31e34baeda14",
            "configId": "4e543e35-a7d4-451f-829d-13db7d5a6550",
            "auto": false,
            "realTrainFrame": "PyTorch",
            "states": "{\"States\": [{\"Time\": 1788362902921, \"State\": 0, \"Status\": \"Pending\"}, {\"Time\": 1788362903545, \"State\": 6, \"Status\": \"Scheduling\"}, {\"Time\": 1788391720425, \"State\": 5, \"Status\": \"Starting\"}, {\"Time\": 1788391988137, \"State\": 1, \"Status\": \"Running\"}]}",
            "requireNodeLabel": [],
            "selectedNodes": [],
            "configName": "config1-2-1",
            "zoneId": "da27a37a-ef05-4972-873b-97dc96e62688",
            "clusterId": "7ca8c76a-0974-4a69-a232-44e4de9254af",
            "zoneDisplayName": "可用区A",
            "clusterDisplayName": "北京-大兴",
            "zoneName": "dx-calc1-zonea",
            "clusterName": "dx-calc1",
            "restartScope": "FailedInstanceOnly",
            "isPrivileged": false,
            "modelStorageInfoItems": [],
            "internalPriority": 0,
            "adminPriorityAdjusted": false,
            "heteroType": 1,
            "isGpuProfiling": false,
            "queueStatus": "QUEUE_STATUS_ACTIVE"
        },
        {
            "id": "1421c639-2c3b-4708-a9cf-95e08e1b86bc",
            "status": "Running",
            "createdTime": "1788248455508",
            "creatorName": "王宁",
            "enqueueTime": "1788248456937",
            "endTime": "0",
            "imageRegion": "PUBLIC",
            "basicImage": "harbor.platform.baai-inner.ac.cn/library/vllm:v0.9.0.3",
            "trainFrame": "PyTorch",
            "duration": "0",
            "dataset": {
                "types": 0,
                "items": [],
                "rootPath": ""
            },
            "workPath": "",
            "restartPolicy": "Never",
            "gitPrefix": "",
            "gitBranch": "",
            "gitCommit": "",
            "code": "",
            "command": "sleep 1440000000000000000",
            "hyperParameter": {},
            "queueName": "tech-platform_research_queue-dev",
            "priority": "high",
            "roleInfos": [
                {
                    "name": "Master",
                    "replicas": 1,
                    "resourceRequestDetail": {
                        "acceleratorModel": "NVIDIA_A100-SXM4-40GB",
                        "acceleratorCount": 8,
                        "cpuCores": 180,
                        "memGib": 760,
                        "sharedMemGib": 380,
                        "acceleratorResourceName": "nvidia.com/gpu",
                        "rdmaSharedCount": 8,
                        "fbMemGib": "0",
                        "cpuModel": "",
                        "acceleratorMemGib": 0
                    },
                    "extraLabelInfo": {},
                    "resourceRegion": "ACCELERATOR_SUITE"
                }
            ],
            "creatorId": "319832889170591804",
            "podInfos": [],
            "quotaId": "4b4007d1-4cb6-40e4-86d1-43ee14167703",
            "queueId": "d357ad08-4c85-471e-9df4-4f8b30066fcb",
            "extraLabelInfo": {},
            "codePackageName": "",
            "projsetId": "11b84cbb-c624-49be-8cd0-149ed5328df2",
            "projId": "cf31e2de-9584-421a-9621-ba812da07bca",
            "projsetName": "tech-platform",
            "projName": "tech-platform_research",
            "events": [],
            "experimentName": "vllm1",
            "experimentType": 1,
            "podGroup": {},
            "experimentId": "f665672b-05c9-4d22-af59-d26cff75df62",
            "slotsPerWorker": 0,
            "slaWaitingTime": "1h",
            "jobOrigin": "JOB_ORIGIN_PORTAL",
            "profilerInfo": {
                "enabled": false,
                "level": "typical",
                "envs": {},
                "storages": []
            },
            "modelVersionId": "",
            "modelVersionIdItems": [],
            "showId": "1421c639-2c3b-4708-a9cf-95e08e1b86bc",
            "configId": "a3252c26-b5d7-4b14-ac82-ae79d85abae8",
            "auto": false,
            "realTrainFrame": "PyTorch",
            "states": "{\"States\": [{\"Time\": 1788248455508, \"State\": 0, \"Status\": \"Pending\"}, {\"Time\": 1788248456937, \"State\": 6, \"Status\": \"Scheduling\"}, {\"Time\": 1788248464419, \"State\": 5, \"Status\": \"Starting\"}, {\"Time\": 1788248466623, \"State\": 1, \"Status\": \"Running\"}]}",
            "requireNodeLabel": [],
            "selectedNodes": [],
            "configName": "config1-1",
            "zoneId": "da27a37a-ef05-4972-873b-97dc96e62688",
            "clusterId": "7ca8c76a-0974-4a69-a232-44e4de9254af",
            "zoneDisplayName": "可用区A",
            "clusterDisplayName": "北京-大兴",
            "zoneName": "dx-calc1-zonea",
            "clusterName": "dx-calc1",
            "restartScope": "FailedInstanceOnly",
            "isPrivileged": false,
            "modelStorageInfoItems": [],
            "internalPriority": 0,
            "adminPriorityAdjusted": false,
            "heteroType": 1,
            "isGpuProfiling": false,
            "queueStatus": "QUEUE_STATUS_ACTIVE"
        }
    ]
}
```


## 6. 获取队列下开发环境详情

URL：https://platform\-multi\.baai\.ac\.cn/api/v1/workspaces/select

方法：POST

Header：

|AIRS\-Token||用户Token|
|---|---|---|
|Airs\-Proj\-id|b121aae3\-2198\-4c91\-9e72\-355aa5a0e050|项目ID|
|Airs\-Projset\-id|a8b8f665\-03ed\-4d6a\-9b2e\-2cb236a59d83|项目集ID|
|AIRS\-Cluster\-ID|7ca8c76a\-0974\-4a69\-a232\-44e4de9254af|集群ID|
|AIRS\-Zone\-ID|da27a37a\-ef05\-4972\-873b\-97dc96e62688|可用区ID|

Body：

```JSON
{
    "paging": {
        "page": 1,
        "pageSize": 10,
        "sort": "",
        "order": ""
    },
    "queueId": "d357ad08-4c85-471e-9df4-4f8b30066fcb",
    "queryStatus": [
        7,
        1
    ],
    "userId": null
}
```

Response

```JSON
{
    "paging": {
        "pageSize": 10,
        "page": 1,
        "total": 1
    },
    "items": [
        {
            "id": "6b4e62c4-89ec-4699-a1a7-86ada9a958ea",
            "name": "wangningdev4",
            "status": 1,
            "queueId": "d357ad08-4c85-471e-9df4-4f8b30066fcb",
            "quotaDetail": {
                "clusterName": "airs-beijing-01",
                "resourceDetail": {
                    "acceleratorModel": "NVIDIA_A100-SXM4-40GB",
                    "acceleratorCount": 1,
                    "cpuCores": 32,
                    "memGib": 100,
                    "sharedMemGib": 50,
                    "acceleratorResourceName": "nvidia.com/gpu",
                    "rdmaSharedCount": 0,
                    "fbMemGib": "0",
                    "cpuModel": "",
                    "acceleratorMemGib": 0
                },
                "quotaId": "",
                "replica": 0,
                "priority": ""
            },
            "advanceConfig": {
                "storageInfo": [
                    {
                        "directoryType": 5,
                        "accessMode": 1,
                        "userId": "0",
                        "volumesPath": "",
                        "mountPointPath": ""
                    },
                    {
                        "directoryType": 4,
                        "accessMode": 1,
                        "userId": "0",
                        "volumesPath": "",
                        "mountPointPath": ""
                    },
                    {
                        "directoryType": 2,
                        "accessMode": 0,
                        "userId": "0",
                        "volumesPath": "",
                        "mountPointPath": ""
                    }
                ],
                "hasJupyter": false
            },
            "creatorId": "319832889170591804",
            "creatorName": "王宁",
            "createdTime": "1782978545769",
            "SSHLogin": "",
            "description": "",
            "otherDirNames": [],
            "imageRegion": "PUBLIC",
            "resourceRegion": "CUSTOMIZED_ACCELERATOR",
            "imageId": "386d6a05-a55c-479a-b9f8-534b51b9ca6f",
            "imageName": "",
            "podName": "job-3abcb5c6-d2b4-4877-82c8-fa05d1db4daa-master-0",
            "projsetId": "11b84cbb-c624-49be-8cd0-149ed5328df2",
            "projId": "cf31e2de-9584-421a-9621-ba812da07bca",
            "projectName": "tech-platform_research",
            "projsetName": "tech-platform",
            "queueName": "tech-platform_research_queue-dev",
            "failReason": "",
            "alias": "wangning",
            "hasBuildingSnapshot": false,
            "currentImageName": "",
            "modelVersionId": "",
            "modelVersionIdItems": [],
            "dataset": {
                "types": 1,
                "items": [],
                "rootPath": ""
            },
            "lastStartTime": "1784103313248",
            "lastStopTime": "1784103292884",
            "lastStopUserId": "0",
            "lastStopUserName": "",
            "isPrivileged": false,
            "jobId": "",
            "clusterId": "7ca8c76a-0974-4a69-a232-44e4de9254af",
            "zoneId": "da27a37a-ef05-4972-873b-97dc96e62688",
            "clusterDisplayName": "北京-大兴",
            "zoneDisplayName": "可用区A",
            "isJupyterCloudIde": false,
            "jupyterServiceToken": "",
            "isAutoSaveSnap": false,
            "isGpuProfiling": false,
            "queueStatus": "QUEUE_STATUS_ACTIVE"
        }
    ]
}
```

`job/select` 的行带 `queueId` / `queueName` / `priority`；共享池任务的行还可能带 `queueCategory`
（`shared_waiting` 按行自己的 `queueCategory` 分池统计就依赖这一点），dedicated 任务的行没有该字段。
`jrun job status` / `experiment jobs` 优先用行上的 `queueCategory`，缺失时再按队列归属 + `priority` 推导
（规则见 §11）。


## 7. 创建实验

URL：https://platform\-multi\.baai\.ac\.cn/api/v1/experiment

方法：POST

Header：

|AIRS\-Token||用户Token|
|---|---|---|
|Airs\-Proj\-id|b121aae3\-2198\-4c91\-9e72\-355aa5a0e050|项目ID|
|Airs\-Projset\-id|a8b8f665\-03ed\-4d6a\-9b2e\-2cb236a59d83|项目集ID|
|AIRS\-Cluster\-ID|7ca8c76a\-0974\-4a69\-a232\-44e4de9254af|集群ID|
|AIRS\-Zone\-ID|da27a37a\-ef05\-4972\-873b\-97dc96e62688|可用区ID|

Body：

```JSON
{
    "projId": "4c5ea2c6-02c3-4c28-a874-7b638f05a8e5",
    "projsetId": "67b36b88-c73b-4d9a-97b1-88bba474bd2f",
    "name": "test-create-experiment",
    "description": "",
    "experimentType": "1",
    "trainFrame": "PyTorch",
    "timeType": 60000,
    "duration": 0,
    "duration1": 0,
    "codeConfig": "0",
    "createdTime": "",
    "delivery": false,
    "mirrorType": "",
    "nativeCluster": "",
    "restartPolicy": "",
    "storageInfo": [
        {
            "directoryType": 5,
            "accessMode": 1
        },
        {
            "directoryType": 4,
            "accessMode": 1
        },
        {
            "directoryType": 2,
            "accessMode": 1
        }
    ],
    "advanceConfigInfos": [
        {
            "codeConfig": "0",
            "configName": "config1",
            "gitPrefix": "",
            "gitee": "",
            "gitBranch": "",
            "gitCommit": "",
            "command": "sleep 300",
            "hyperParameterPresent": [
                {
                    "key": "ENV",
                    "value": "ENV_VAL"
                }
            ],
            "hyperParameter": {
                "ENV": "ENV_VAL"
            },
            "slotsPerWorker": 0,
            "code": "",
            "codePath": "",
            "queueName": "",
            "resourceConfigList": [
                {
                    "dataset": {
                        "items": []
                    },
                    "id": "",
                    "imageName": "",
                    "priority": "high",
                    "queueId": "eeed1116-9721-4a5f-87d6-6daa56d5bd54",
                    "queueName": "jiuding-test_airs-test1_queue1",
                    "quotaId": "",
                    "podRestartPolicy": "Never",
                    "restartScope": "FailedInstanceOnly",
                    "roleInfoList": [
                        {
                            "name": "Master",
                            "replicas": 1,
                            "resourceRegion": "CUSTOMIZED_ACCELERATOR",
                            "resourceRequestDetail": {
                                "acceleratorModel": "NVIDIA_A100-SXM4-40GB",
                                "acceleratorCount": 0,
                                "cpuCores": 2,
                                "memGib": 2,
                                "sharedMemGib": 1,
                                "rdmaSharedCount": 0
                            }
                        }
                    ],
                    "basicImage": "harbor.platform.baai-inner.ac.cn/library/pytorch-sshd:23.08",
                    "imageRegion": "PUBLIC",
                    "zoneId": "da27a37a-ef05-4972-873b-97dc96e62688",
                    "clusterId": "7ca8c76a-0974-4a69-a232-44e4de9254af",
                    "clusterDisplayName": "北京-大兴",
                    "zoneDisplayName": "可用区A",
                    "modelStorageInfo": {
                        "repoType": "PRIVATE",
                        "modelVersionId": ""
                    },
                    "modelStorageInfoItems1": [],
                    "modelStorageInfoItems": [],
                    "sourceType": "ONLINE_MODEL",
                    "selectedNodes": []
                }
            ],
            "queueId": "",
            "resourceConfigListCatch": [
                {
                    "dataset": {
                        "items": []
                    },
                    "id": "",
                    "imageName": "",
                    "priority": "high",
                    "queueId": "",
                    "queueName": "",
                    "quotaId": "",
                    "podRestartPolicy": "Never",
                    "restartScope": "FailedInstanceOnly",
                    "roleInfoList": [],
                    "basicImage": "",
                    "imageRegion": "PRIVATE",
                    "zoneId": "",
                    "clusterId": "",
                    "clusterDisplayName": "",
                    "zoneDisplayName": "",
                    "modelStorageInfo": {
                        "repoType": "PRIVATE",
                        "modelVersionId": ""
                    },
                    "modelStorageInfoItems1": [],
                    "modelStorageInfoItems": [],
                    "sourceType": "ONLINE_MODEL"
                }
            ]
        }
    ],
    "experimentId": "",
    "nameSpace": "",
    "creator": "于志浩",
    "creatorId": "319833125557370885",
    "profilerInfo": {
        "enabled": false,
        "level": "typical"
    },
    "heteroType": 1,
    "modelStorageInfo": {},
    "flag": false
}
```

Response:

```JSON
{
    "experimentId": "ea62a26e-2a63-43cf-9399-a15a5524139e",
    "experimentName": "test-create-experiment"
}
```


## 8. 查询实验（列表 / 详情）

URL：https://platform\-multi\.baai\.ac\.cn/api/v1/experiment/select

方法：POST

Header：

|AIRS\-Token||用户Token|
|---|---|---|
|Airs\-Proj\-id||项目ID|
|Airs\-Projset\-id||项目集ID（**必填**，缺省 403）|

Body（按名称，平台侧为模糊匹配，客户端需再做一次精确比较）：

```JSON
{
    "paging": {"page": 1, "pageSize": 100, "sort": "", "order": ""},
    "name": "test-exp"
}
```

Body（按 ID，精确匹配；jrun 用它读实验详情）：

```JSON
{
    "paging": {"page": 1, "pageSize": 1},
    "experimentId": "c347c52e-5772-4cfc-b03b-cf3b0499f79e"
}
```

Response：`experimentSummaryInfos` 数组，每一项就是**完整实验文档**（含
`advanceConfigInfos`、`storageInfo`、`projId`/`projsetId`、`creatorId` 等）：

```JSON
{
    "paging": {"pageSize": 1, "page": 1, "total": 1},
    "experimentSummaryInfos": [
        {
            "experimentId": "c347c52e-5772-4cfc-b03b-cf3b0499f79e",
            "experimentName": "test-exp",
            "description": "",
            "trainFrame": "PyTorch",
            "restartPolicy": "Never",
            "storageInfo": [
                {"directoryType": 5, "accessMode": 1, "userId": "319833164123996236",
                 "volumesPath": "", "mountPointPath": "", "medium": "STORAGE_MEDIUM_FLASH"}
            ],
            "advanceConfigInfos": [
                {
                    "configName": "config1",
                    "confId": "31e65177-b167-4fd6-98c7-b6a517ab02bd",
                    "command": "sleep infinity",
                    "hyperParameter": {},
                    "resourceConfigList": ["...同创建接口..."]
                }
            ],
            "creatorId": "319833164123996236",
            "projId": "e31a8bd7-5c5e-47d5-a070-4ab934bff3c9",
            "projsetId": "a7d74c82-9265-41a6-a5c8-9828efde24ae",
            "experimentType": 1,
            "totalJobCount": 26,
            "runningJobCount": 0
        }
    ]
}
```

说明：

- 没有 `data` 包装；`GET /experiment/{id}`、`POST /experiment/list`、
  `POST /experiment/detail` 均返回 `500 Method Not Allowed`，不要使用。
- `name` 过滤是模糊的（`test-exp` 会命中 `test-exp-2`），需要精确名请自行比较
  `experimentName`。
- 来源：2026-12 只读探测（`scripts/probe_platform.py read`）。

---


## 9. 编辑实验

URL：https://platform\-multi\.baai\.ac\.cn/api/v1/experiment/{experimentId}

方法：PUT

Header：

|AIRS\-Token||用户Token|
|---|---|---|
|Airs\-Proj\-id||项目ID|
|Airs\-Projset\-id||项目集ID（必填，缺省 403）|

Body：`experimentId` + `createExperimentRequest`（完整实验文档，**全量替换**语义，
`advanceConfigInfos` 会被整体覆盖）：

```JSON
{
    "experimentId": "c347c52e-5772-4cfc-b03b-cf3b0499f79e",
    "createExperimentRequest": {
        "experimentId": "c347c52e-5772-4cfc-b03b-cf3b0499f79e",
        "name": "test-exp",
        "experimentName": "test-exp",
        "description": "",
        "trainFrame": "PyTorch",
        "restartPolicy": "Never",
        "storageInfo": ["...同创建接口..."],
        "advanceConfigInfos": ["...整体替换为当前工作集..."],
        "creatorId": "319833164123996236",
        "projId": "e31a8bd7-5c5e-47d5-a070-4ab934bff3c9",
        "projsetId": "a7d74c82-9265-41a6-a5c8-9828efde24ae",
        "experimentType": 1
    }
}
```

说明（2026-12 实测踩过的两个坑）：

- **`name` 必填**：`experiment/select` 返回的文档只有 `experimentName`，直接原样 PUT 会得到
  `500 ... invalid CreateExperimentRequest.Name: value length must be at least 1 runes`。
  平台前端两个字段都发，jrun 在缺 `name` 时从 `experimentName` 补。
- `confId` 可以不传或传旧值，平台会重新分配；想删掉某个 config 就是提交不含它的
  `advanceConfigInfos` 列表（不会因此 stop 已启动的 job）。

---


## 10. 删除实验

- **路径**：`POST /api/v1/experiment/delete`
- **认证**：`AIRS-Token` + `AIRS-Proj-ID` + `AIRS-Projset-ID`
- **来源**：2026-09 平台前端抓包（实验管理列表页删除操作）

Body（支持批量）：

```json
{
  "experimentItems": [
    {
      "experimentId": "c347c52e-5772-4cfc-b03b-cf3b0499f79e",
      "experimentName": "test-job",
      "creatorId": "310419076713283592",
      "archive": 1
    }
  ]
}
```

> **注意**：body 中 `"archive": 1` 表明平台侧是「归档」语义而非物理删除
> （前端「实验管理」页有 `archive=false` 查询参数）。对已提交 job 的影响
> 未实测确认，`jrun experiment delete` 的命令 help 中向用户注明了归档语义。

jrun 实现：`PlatformAPI.delete_experiment()`（`jrun experiment delete`）。
`creatorId` 为必填字段，服务端不从 token 推导，调用前经 `userinfo` 解析
（同 `create_experiment`）。projset 上下文缺省时回落到账号第一个已加入的
projset（同 `job_snapshots` 的 `_default_projset_id`）。

---


## 11. 获取任务明细

URL：https://platform\-multi\.baai\.ac\.cn/api/v1/job\-snapshots/select

方法：POST

Header：

|AIRS\-Token||用户Token|
|---|---|---|
|Airs\-Proj\-id|b121aae3\-2198\-4c91\-9e72\-355aa5a0e050|项目ID|
|Airs\-Projset\-id|a8b8f665\-03ed\-4d6a\-9b2e\-2cb236a59d83|项目集ID|
|AIRS\-Cluster\-ID|7ca8c76a\-0974\-4a69\-a232\-44e4de9254af|集群ID|
|AIRS\-Zone\-ID|da27a37a\-ef05\-4972\-873b\-97dc96e62688|可用区ID|

Body：

```JSON
{
    "paging": {
        "page": 1,
        "pageSize": 10,
        "sort": "",
        "order": ""
    },
    "timeBegin": 1788192000000, // 可选
    "timeEnd": 1788537599000,  // 可选
    "projsetId": null,
    "projId": "4c5ea2c6-02c3-4c28-a874-7b638f05a8e5",
    "queueIds": [],
    "clusterIds": [
        "7ca8c76a-0974-4a69-a232-44e4de9254af"
    ],
    "zoneIds": [
        "da27a37a-ef05-4972-873b-97dc96e62688"
    ],
    "ownerName": "luna-openclaw" // 可选
}
```

Response：

```JSON
{
    "paging": {
        "pageSize": 10,
        "page": 1,
        "total": 2
    },
    "items": [
        {
            "jobId": "921481b4-3afd-48b8-886a-673b1c6d423d",
            "ownerId": "40a604a7-0717-4ba2-9152-03a29022338f",
            "ownerType": "workspace",
            "ownerName": "luna-openclaw",
            "priority": "high",
            "creatorId": "319833574280798237",
            "creatorName": "董娜",
            "state": 1,
            "stateName": "Running",
            "beginTime": "1788449850847",
            "enqueueTime": "1788449851410",
            "startedTime": "1788449851000",
            "endTime": "0",
            "projsetId": "67b36b88-c73b-4d9a-97b1-88bba474bd2f",
            "projId": "4c5ea2c6-02c3-4c28-a874-7b638f05a8e5",
            "queueId": "eeed1116-9721-4a5f-87d6-6daa56d5bd54",
            "quotaId": "8581d506-7b57-4adf-adad-48dcea37e34b",
            "projsetName": "jiuding-test",
            "projName": "jiuding-test_airs-test1",
            "queueName": "jiuding-test_airs-test1_queue1",
            "clusterName": "dx-calc1",
            "clusterId": "7ca8c76a-0974-4a69-a232-44e4de9254af",
            "clusterDisplayName": "北京-大兴",
            "zoneName": "dx-calc1-zonea",
            "zoneId": "da27a37a-ef05-4972-873b-97dc96e62688",
            "zoneDisplayName": "可用区A",
            "acceleratorType": "NVIDIA_A100-SXM4-40GB",
            "acceleratorReq": 0,
            "acceleratorUtil": -1,
            "fbmemUtil": -1,
            "cpuReq": 2,
            "cpuUtil": 0.0015225725,
            "memReqGib": 8,
            "memUtil": 0.0518893068
        },
        {
            "jobId": "70368225-f80c-4f96-a0e6-f5f1ac33a064",
            "ownerId": "40a604a7-0717-4ba2-9152-03a29022338f",
            "ownerType": "workspace",
            "ownerName": "luna-openclaw",
            "priority": "high",
            "creatorId": "319833574280798237",
            "creatorName": "董娜",
            "state": 4,
            "stateName": "Cancelled",
            "beginTime": "1788250209207",
            "enqueueTime": "1788250210398",
            "startedTime": "1788250211000",
            "endTime": "1788449848756",
            "projsetId": "67b36b88-c73b-4d9a-97b1-88bba474bd2f",
            "projId": "4c5ea2c6-02c3-4c28-a874-7b638f05a8e5",
            "queueId": "eeed1116-9721-4a5f-87d6-6daa56d5bd54",
            "quotaId": "8581d506-7b57-4adf-adad-48dcea37e34b",
            "projsetName": "jiuding-test",
            "projName": "jiuding-test_airs-test1",
            "queueName": "jiuding-test_airs-test1_queue1",
            "clusterName": "dx-calc1",
            "clusterId": "7ca8c76a-0974-4a69-a232-44e4de9254af",
            "clusterDisplayName": "北京-大兴",
            "zoneName": "dx-calc1-zonea",
            "zoneId": "da27a37a-ef05-4972-873b-97dc96e62688",
            "zoneDisplayName": "可用区A",
            "acceleratorType": "NVIDIA_A100-SXM4-40GB",
            "acceleratorReq": 0,
            "acceleratorUtil": -1,
            "fbmemUtil": -1,
            "cpuReq": 2,
            "cpuUtil": 0.0030847143,
            "memReqGib": 8,
            "memUtil": 0.0545940553
        }
    ]
}
```

响应行**不带 `queueCategory`**：只有 `queueId` / `queueName` / `priority`。
`jrun gpu-usage` 因此按下面的顺序推导每个任务所属的类别：

1. 行上有 `queueCategory` 就直接用它（该接口目前不返回）；
2. 否则用 `queueId` 对一次队列列表（`queue/select` 的 dedicated 列表 + 一次不带 `queueCategory` 的
   `shared-queue/list`）：在 dedicated 列表里 → `dedicated`；在共享池列表里 → 看行上的 `priority`，
   `high` → `public`、`low` → `idle`，其他 → `shared`；
3. 队列不在当前可见的 projset 内 → `-`。

`priority` 之所以能区分共享池的两种模式，是因为平台对 public / idle 强制固定优先级（`high` / `low`，
不匹配会被 `QueueCategoryPriorityMismatch` 拒绝）；dedicated 队列接受任意优先级，所以必须先确认该
`queueId` 不属于 dedicated，单看 `priority` 不够。


## 12. 获取事项

URL：https://platform\-multi\.baai\.ac\.cn/api/v1/approval/project\-ownership/tree

方法：POST

Header：

|AIRS\-Token||用户Token|
|---|---|---|
|Airs\-Proj\-id|b121aae3\-2198\-4c91\-9e72\-355aa5a0e050|项目ID|
|Airs\-Projset\-id|a8b8f665\-03ed\-4d6a\-9b2e\-2cb236a59d83|项目集ID|
|AIRS\-Cluster\-ID|7ca8c76a\-0974\-4a69\-a232\-44e4de9254af|集群ID|
|AIRS\-Zone\-ID|da27a37a\-ef05\-4972\-873b\-97dc96e62688|可用区ID|

Response：

```JSON
{
    "levels": [
        {
            "level": "department",
            "title": "部门",
            "depth": 1
        },
        {
            "level": "special",
            "title": "专项",
            "depth": 2
        },
        {
            "level": "module",
            "title": "模块",
            "depth": 3
        },
        {
            "level": "item",
            "title": "事项",
            "depth": 4
        }
    ],
    "total": 320,
    "tree": [
        {
            "id": "363",
            "parentId": "0",
            "level": "department",
            "depth": 1,
            "path": "/363/",
            "name": "九鼎测试部门",
            "owner": "",
            "dueDate": "",
            "teamId": "73",
            "children": [
                {
                    "id": "364",
                    "parentId": "363",
                    "level": "special",
                    "depth": 2,
                    "path": "/363/364/",
                    "name": "测试专项",
                    "owner": "专项负责人",
                    "dueDate": "2026-11-30",
                    "teamId": "0",
                    "children": [
                        {
                            "id": "365",
                            "parentId": "364",
                            "level": "module",
                            "depth": 3,
                            "path": "/363/364/365/",
                            "name": "测试模块",
                            "owner": "模块负责人",
                            "dueDate": "2026-11-30",
                            "teamId": "0",
                            "children": [
                                {
                                    "id": "366",
                                    "parentId": "365",
                                    "level": "item",
                                    "depth": 4,
                                    "path": "/363/364/365/366/",
                                    "name": "测试事项",
                                    "owner": "事项负责人",
                                    "dueDate": "2026-11-30",
                                    "teamId": "0",
                                    "children": []
                                }
                            ]
                        }
                    ]
                }
            ]
        }
    ],
    "departmentName": "九鼎测试部门"
}
```


## 13. 创建 JOB（前端抓包）

> **注意（2026-12 更正）**：本节是从前端抓到的写法，按 `POST /api/v1/experiment` +
> `experimentId` 提交时，平台会把它当成**新建实验**处理，返回
> `500 dupilcated experiment in same project`。真正起任务的接口是
> `POST /api/v1/job`（且必须带 `jobOrigin: "JOB_ORIGIN_CLI"`），见第 14 节
> 「创建 JOB（实际接口）」。本节的 `approvalInfo` 字段说明仍然适用。

URL：https://platform\-multi\.baai\.ac\.cn/api/v1/experiment

方法：POST

Header：

|AIRS\-Token||用户Token|
|---|---|---|
|Airs\-Proj\-id|b121aae3\-2198\-4c91\-9e72\-355aa5a0e050|项目ID|
|Airs\-Projset\-id|a8b8f665\-03ed\-4d6a\-9b2e\-2cb236a59d83|项目集ID|
|AIRS\-Cluster\-ID|7ca8c76a\-0974\-4a69\-a232\-44e4de9254af|集群ID|
|AIRS\-Zone\-ID|da27a37a\-ef05\-4972\-873b\-97dc96e62688|可用区ID|

Body：参数与创建实验基本一致，advanceConfigInfos 中有且只有一个元素。增加了approvalInfo 字段。

```JSON
{
    "experimentId": "e92de430-990d-4df1-b6b7-e5b4d77415a2",
    "experimentName": "test-exp",
    "description": "",
    "createdTime": "1793945326789",
    "trainFrame": "PyTorch",
    "restartPolicy": "Never",
    "storageInfo": [
        {
            "directoryType": 5,
            "accessMode": 1,
            "userId": "310419076713283592",
            "volumesPath": "",
            "mountPointPath": "",
            "medium": "STORAGE_MEDIUM_FLASH"
        },
        {
            "directoryType": 4,
            "accessMode": 1,
            "userId": "0",
            "volumesPath": "",
            "mountPointPath": "",
            "medium": "STORAGE_MEDIUM_FLASH"
        },
        {
            "directoryType": 2,
            "accessMode": 1,
            "userId": "0",
            "volumesPath": "",
            "mountPointPath": "",
            "medium": "STORAGE_MEDIUM_FLASH"
        }
    ],
    "advanceConfigInfos": [
        {
            "configName": "config1",
            "command": "sleep 100",
            "hyperParameter": {},
            "resourceConfigList": [
                {
                    "id": "b11ce141-abca-4501-8cbf-5cea53247c2e",
                    "queueId": "34547e06-947e-4f3e-9760-e8cadb6720d1",
                    "priority": "high",
                    "roleInfoList": [
                        {
                            "name": "Master",
                            "replicas": 1,
                            "resourceRequestDetail": {
                                "acceleratorModel": "NVIDIA_V100-SXM2-32GB",
                                "acceleratorCount": 1,
                                "cpuCores": 10,
                                "memGib": 64,
                                "sharedMemGib": 32,
                                "acceleratorResourceName": "nvidia.com/gpu",
                                "rdmaSharedCount": 1,
                                "fbMemGib": "0",
                                "cpuModel": "",
                                "acceleratorMemGib": 0
                            },
                            "extraLabelInfo": {},
                            "resourceRegion": "ACCELERATOR_SUITE"
                        }
                    ],
                    "quotaId": "",
                    "queueName": "NVIDIA_V100-SXM2-32GB",
                    "imageRegion": "PUBLIC",
                    "basicImage": "harbor-dev.platform.baai-inner.ac.cn/library/pytorch-sshd:20260506100213",
                    "acceleratorModel": "NVIDIA_V100-SXM2-32GB",
                    "podRestartPolicy": "Never",
                    "zoneId": "46751a80-24bf-4bc5-816a-d1554f8d02d5",
                    "clusterId": "933f03b6-320f-4300-9a4d-927c737d52f1",
                    "restartScope": "FailedInstanceOnly",
                    "internalPriority": 0,
                    "isGpuProfiling": false,
                    "queueStatus": "QUEUE_STATUS_ACTIVE",
                    "queueCategory": "QUEUE_CATEGORY_PUBLIC",
                    "queuePriorityMode": "normal",
                    "approvalInfo": {
                        "cardCount": 1,
                        "cardModel": "NVIDIA_V100-SXM2-32GB",
                        "durationHours": 72,
                        "usageDesc": "用途说明，至少50字。用途说明，至少50字。用途说明，至少50字。用途说明，至少50字。用途说明，至少50字。用途说明，至少50字。",
                        "enableCheckpoint": true,
                        "ownership": {
                            "itemId": "366",
                            "department": "九鼎测试部门",
                            "special": "测试专项",
                            "module": "测试模块",
                            "item": "测试事项",
                            "path": "九鼎测试部门/测试专项/测试模块/测试事项"
                        }
                    }
                }
            ],
            "confId": "b40fe782-d330-41fb-b6a1-969910f2dcee"
        }
    ],
    "creatorId": "310419076713283592",
    "creatorName": "于志浩",
    "totalJobCount": 0,
    "nativeCluster": "default-cluster",
    "projsetId": "3f13358f-efd8-4f7b-a169-99129988b9f0",
    "projId": "26c8d9cc-99de-44a1-8870-ed0cd639e887",
    "experimentType": 1,
    "projsetName": "airs-qa",
    "projName": "airs-qa_project1",
    "heteroType": 1,
    "updatedTime": "1793945460009",
    "runningJobCount": 0,
    "confId": "b40fe782-d330-41fb-b6a1-969910f2dcee",
    "name": "test-exp",
    "jobOrigin": 1,
    "isPrivileged": false
}
```

approvalInfo字段说明：

cardCount：所有role卡数之和，需与role中保持一致

cardModel：加速卡，与role保持一致

durationHours：期望使用时长，超过72小时需要将 queuePriorityMode 改为high，走高优审批

usageDesc: 用途说明，至少50字

enableCheckpoint：是否保存checkpoint

ownership：事项相关，取自获取事项接口


---


## 14. 创建 JOB（实际接口）

URL：https://platform\-multi\.baai\.ac\.cn/api/v1/job

方法：POST

Header：

|AIRS\-Token||用户Token|
|---|---|---|
|Airs\-Proj\-id||项目ID|
|Airs\-Projset\-id||项目集ID|

Body：airsctl `job run` 实际发送的结构（token 与项目上下文也可放在 `header` 信封里）：

```JSON
{
    "header": {
        "context": {"projId": "e31a8bd7-...", "projsetId": "a7d74c82-..."},
        "token": "<用户Token>",
        "trace": {"id": "<uuid>"}
    },
    "experimentId": "e92de430-990d-4df1-b6b7-e5b4d77415a2",
    "name": "test-exp",
    "experimentType": 1,
    "creatorId": "319833164123996236",
    "experimentOwnerId": "319833164123996236",
    "projId": "e31a8bd7-5c5e-47d5-a070-4ab934bff3c9",
    "projsetId": "a7d74c82-9265-41a6-a5c8-9828efde24ae",
    "nameSpace": "airs",
    "nativeCluster": "default-cluster",
    "restartPolicy": "Never",
    "trainFrame": "MPI",
    "modelStorageInfo": {},
    "storageInfo": ["...同实验文档..."],
    "jobOrigin": "JOB_ORIGIN_CLI",
    "confId": "31e65177-b167-4fd6-98c7-b6a517ab02bd",
    "confName": "config1",
    "advanceConfigInfos": ["<取自实验文档的那个 config，有且只有一个>"]
}
```

`header.trace.id` 用本次请求的 `X-Request-Id`（同一个值），见「超时与请求追踪」。

Response：

```JSON
{"jobId": "8b88abda-3897-40f7-88b5-956ba5049205"}
```

说明：

- `jobOrigin: "JOB_ORIGIN_CLI"` 是关键：少了它，或把同样内容发到
  `POST /api/v1/experiment`，平台都会按「新建实验」处理并报
  `duplicated experiment in same project`。
- 公共池 job 的 `resourceConfigList[0]` 额外带 `approvalInfo` 与
  `queuePriorityMode`，字段语义见「创建JOB」一节的说明。
- 响应不保证总带 `jobId`；没有时用 `job/select` 按 `experimentId` + `configName`
  取 `createdTime` 最新的 job。
- 来源：2026-12 从 airsctl 二进制反推 + 本地假网关抓包，并在真实平台提交验证。

---


## 15. 停止 JOB

URL：https://platform\-multi\.baai\.ac\.cn/api/v1/job/cancel

方法：POST

Header：

|AIRS\-Token||用户Token|
|---|---|---|
|Airs\-Proj\-id||项目ID|
|Airs\-Projset\-id||项目集ID|

Body（`jobIds` 为数组，token/上下文也可写在 `header` 里）：

```JSON
{
    "header": {
        "context": {"projId": "e31a8bd7-...", "projsetId": "a7d74c82-..."},
        "token": "<用户Token>",
        "trace": {"id": "<uuid>"}
    },
    "jobIds": ["8b88abda-3897-40f7-88b5-956ba5049205"]
}
```

说明：对应 `airsctl job stop`，可停止运行中 / 排队中 / 审批中的 job。
`header.trace.id` 用本次请求的 `X-Request-Id`（同一个值），见「超时与请求追踪」。

---


## 16. 归档 JOB

URL：https://platform\-multi\.baai\.ac\.cn/api/v1/job/archive

方法：POST

Header / Body：与「停止JOB」完全一致，只把路径换成 `/archive`。

说明：对应 `airsctl job cancel`，只归档**已结束**的 job（未结束会被平台拒绝）。
所以 `jrun job remove` 的流程是：先 `/job/cancel` 停止并轮询到结束，再
`/job/archive` 归档。


## 17. 公共资源池与闲时资源

- **公共队列列表**：`POST /api/v1/shared-queue/list`
- **项目集共享队列作业计数**：`POST /api/v1/shared-queue/job-count`
- **共享队列限制**：`POST /api/v1/shared-queue/config`
- **认证**：`AIRS-Token`，有对应值时附带 `AIRS-Proj-ID` / `AIRS-Projset-ID`

公共（public）和闲时（idle）是同一批共享资源池的两种提交方式：平台只有一份
共享资源池列表，`queueCategory` 表示提交模式。`jrun queues` 因此把每个共享
资源池在 `public` 和 `idle` 下各列一次，RUN/LIMIT 按模式分别统计。

### shared-queue/list

jrun 实现：`PlatformAPI.list_shared_queues()`（`jrun queues`、`find_queue` 的
public/idle 分支）。

Body（`projId` / `projsetId` / `queueCategory` 只在有值时发送）：

```json
{
  "paging": {"order": "", "page": 1, "pageSize": 100, "sort": "", "total": 0},
  "projId": "b121aae3-2198-4c91-9e72-355aa5a0e050",
  "projsetId": "a8b8f665-03ed-4d6a-9b2e-2cb236a59d83",
  "queueCategory": "QUEUE_CATEGORY_PUBLIC"
}
```

**项目集范围（2026-12-15 实测）**：不带 `projsetId` 时平台返回**全部**共享资源池，
包括 `visibleProjsets` 不含本账号项目集的池子（baai-safety 实测：不带时 19 个，带上
唯一加入的项目集时 8 个）；这些池子对本账号既不能提交，也不出现在本项目集的
`shared-queue/job-count` 里。因此 `list_shared_queues()` 在调用方没给 `projset_id`
时，与 `list_queues()` 一样逐个查询已加入的项目集，并按 `queueId` 合并；账号没有加入
任何项目集时才退回不带 `projsetId` 的查询。行上的 `visibleProjsets` 为空表示对所有
项目集可见。
`jrun queues --all`（`list_shared_queues(all_pools=True)`）不做这层收窄，发一次不带
`projsetId` 的请求列出平台全部资源池，即使同时给了 `--projset-id`。

**这个列表接口只返回可见的资源池，共享池列表改由 `shared-queue/job-count` 提供
（2026-12-23 实测）**：baai-safety 账号下，带项目集的 `shared-queue/list` 在 public
和 idle 两种模式下都只返回 6 个池子（`visibleProjsets` 不含本账号项目集的池子被过滤掉），
而 `shared-queue/job-count` 带 `queueCategory: QUEUE_CATEGORY_IDLE` 时返回全部 20 个
（`allProjsets` 取 true/false 都一样；public 模式仍是本项目集可用的 6 个）。闲时模式
不受 `visibleProjsets` 限制。job-count 每行的 `queue` 字段就是与 list 相同的队列对象，
所以 `PlatformAPI.list_shared_queues()`（不带 `all_pools`）改为按模式调用
`shared-queue/job-count`，取 `row.queue` 作为队列行并写回 `queueCategory`；不给
`queue_category` 时合并 public 与 idle 两种模式、按 `queueId` 去重。不带 `projset_id`
时直接用 job-count 的默认项目集（第一个已加入的项目集），不再逐个项目集查询。
`jrun queues --all` 仍走不带 `projsetId` 的 `shared-queue/list`。
`jrun queues` 每个共享模式只读一次 job-count，同时用作资源池列表和 RUN/LIMIT 计数；
job-count 读取失败时该模式的共享池不显示，并在 stderr 打印 warning。

响应：行列表位于 `sharedQueues[]`（部分版本为 `items[]`）。每行可能是队列对象
本身，也可能包了一层 `{"queue": {...}}`，jrun 两种都接受，并把请求的
`queueCategory` 写回每行。队列对象的关键字段：

- `queueId`（或 `id`）/ `name` / `quotaId` / `sharedQuotaId` / `clusterId` /
  `zoneId` —— 提交所需定位信息，经 `queue_location_info()` 提取。
- `acceleratorModel` / `quota.acceleratorCount` / `used.acceleratorCount` ——
  `queue_free_resources()` 据此计算总量/已用/空闲卡数。
- `clusterName` / `clusterDisplayName` / `zoneName` / `zoneDisplayName`（或
  `quotaInfoList[]` 中的同名字段）—— 地域/可用区名称，用于 `region_name` /
  `zone_name` 匹配。
- `projsetName` / `projName` / `projId` / `projsetId` —— 若存在，用于
  `project_set_name` / `project_name` 过滤。

```json
{
  "sharedQueues": [
    {
      "queue": {
        "queueId": "5f0c...", "name": "Public-Pool-NVIDIA-V100",
        "quotaId": "9a1e...", "sharedQuotaId": "77b2...",
        "acceleratorModel": "NVIDIA_V100-PCIE-32GB",
        "quota": {"acceleratorCount": 64}, "used": {"acceleratorCount": 40},
        "clusterId": "7ca8...", "clusterDisplayName": "北京-大兴",
        "zoneId": "da27...", "zoneDisplayName": "可用区A"
      }
    }
  ]
}
```

提交时，`resourceConfig.queueCategory` 使用枚举名 `QUEUE_CATEGORY_PUBLIC` 或
`QUEUE_CATEGORY_IDLE`，并复用对应队列位置字段（camelCase 的 `queueId`、
`quotaId`、`sharedQuotaId`、`clusterId`、`zoneId`）。REST 接口一律接受**枚举名**
（`imageRegion` 同理：`"PUBLIC"`/`"PRIVATE"`），jrun 不需要再做数字转换。

### shared-queue/job-count

jrun 实现：`PlatformAPI.list_shared_queue_job_counts()`（`jrun queues` 的
RUN 列，以及不带 `--all` 时的共享资源池列表，见上节）。未显式传 `projset_id` 时使用账号第一个已加入的项目集。

Body（`projsetId` / `zoneId` 只在有值时发送）：

```json
{
  "paging": {"order": "", "page": 1, "pageSize": 100, "sort": "", "total": 0},
  "queueCategory": "QUEUE_CATEGORY_IDLE",
  "allProjsets": false,
  "onlyQueueing": false,
  "projsetId": "a8b8f665-03ed-4d6a-9b2e-2cb236a59d83",
  "zoneId": "da27a37a-ef05-4972-873b-97dc96e62688"
}
```

`queueCategory` 只能是 `QUEUE_CATEGORY_PUBLIC` 或 `QUEUE_CATEGORY_IDLE`。

响应：`items[]`（部分版本为 `sharedQueueJobCounts[]`），每行对应一个共享队列：
`queue.queueId`（或 `queue.id`）标识队列，`jobCount`、`runningCount`、
`queueingCount`、`queueingHighCount`、`approvingCount` 为本项目集在该模式下的
作业数；`allProjsets: true` 时统计所有项目集（2026-11-25 实测可用）。

**等待任务数与等待卡数**（`PlatformAPI.shared_waiting()`，auto 选队列和
`jrun queues` 的 WAITING / WAIT_CARDS 列）：返回 `(counts, cards)`，键为
`(模式, queueId)`，一次读取同时得出，避免显示和落位对不上。每种模式先调用一次
`allProjsets: true` 的 job-count 拿到池子：

- **公共池**：等待数 = `queueingCount`，即该模式下所有项目集处于 **Pending** 的
  任务数；Scheduling 的任务已经计入 quota，不挡后面的任务，不算等待（2026-12-03
  用 `job/select` 按 `queueId` 逐个核对：`queueingCount` 与 Pending 数完全一致）。
  卡数对 `queueingCount > 0` 的池子再发一次 `job/select`（`queueId` +
  `job_state: [0]`），把 Pending 的 `totalAcceleratorCount` 相加。
- **闲时池**：没有排队阶段，提交后直接进入 Scheduling，拿不到卡就停在 Scheduling。
  所以等待数 = 该池 `queueCategory == QUEUE_CATEGORY_IDLE` 的 Scheduling（及
  Pending）任务数，卡数是它们的 `totalAcceleratorCount` 之和；一次 `job/select`
  （`queueId` + `job_state: [0, 6]`，不带项目集头）同时得到这两个数。
- `job/select` 的 body 里写 `queueCategory` 不生效（2026-12-03 实测：PUBLIC 和
  IDLE 返回同样的 total），只能拿到行之后按行自己的 `queueCategory` 分。

注意 `allProjsets: true` 统计的是全平台，含其他项目集的任务；平台网页的队列任务
列表只显示本项目集，两者不一致是正常的。此前（2026-11-25）用
`jobCount − runningCount − approvingCount` 把 Scheduling 也算进了公共排队，已改正。

注意 `shared-queue/list` 的 `quota`/`used` **只描述公共额度**，不含闲时任务的占用：
`Public-Pool-NVIDIA-V100` 上有两个闲时任务跑着、占 13 张卡，`used.acceleratorCount`
仍然是 0。闲时任务可以调度到整个物理集群的任意空闲卡上（2026-12-15 与平台方确认），
不受公共额度约束，而集群的物理总卡数没有任何已文档化的接口返回（`queue/select`、
`shared-queue/list`/`job-count`/`config`、`job-snapshots/select` 都没有这个数）。所以：

- `jrun queues` 的 idle 行 TOTAL/FREE 显示 `-`（`--json` 为 `null`），USED 是闲时任务
  实际占用的卡（`PlatformAPI.shared_idle_used_cards()`，见下）。
- 落位时 idle 候选不看空闲卡、不受公共额度总数限制、也不消耗公共空闲卡，只按排队的
  闲时卡数判断（`placement._starts_now`）。

**闲时已用卡**（`PlatformAPI.shared_idle_used_cards(queue_ids)`）：每个共享池发
`job/select`（`queueId` + `job_state: [1, 5]` = Running/Starting，不带项目集头，
统计全平台），分页读完，取 `queueCategory == QUEUE_CATEGORY_IDLE` 的行把
`totalAcceleratorCount` 相加。Scheduling 的闲时任务还没有卡，算等待而不是占用，
因此不计入 USED。2026-12-15 实测 `Public-Pool-Nvidia-H100`：公共 quota 424 /
used 400，闲时任务另占 58 卡，与 used 无关。

共享资源池按 FIFO 处理，每种模式只排在自己模式的等待任务之后
（`api.shared_waiting_ahead()`）：公共任务排在等待中的公共任务之后；闲时任务可用
集群任意卡，所以只排在等待中的闲时任务之后，不被排队的公共任务挡住。`jrun queues` 只读取 `queue.queueId`
和 `runningCount`；`PlatformAPI.shared_queue_budgets()`（auto 选队列和
scheduler）对**每一行（即每个共享队列）分别**用 `runningCount + queueingCount`
与该队列的上限相减，得到该队列的剩余提交名额。名额是队列级的，不在项目集内跨池
相加：一个池子跑满不会占用另一个池子的名额。

```json
{
  "items": [
    {"queue": {"queueId": "5f0c...", "name": "Public-Pool-NVIDIA-V100"},
     "runningCount": 2, "queueingCount": 1}
  ]
}
```

### shared-queue/config

jrun 实现：`PlatformAPI.shared_queue_limits()`（`jrun queues` 的 LIMIT 列）。
未显式传 `projset_id` 时使用账号第一个已加入的项目集。

Body：

```json
{"projId": "", "projsetId": "a8b8f665-03ed-4d6a-9b2e-2cb236a59d83"}
```

响应：`items[]`，每项为 `{configKey, configValue}`；`configValue` 可能是字符串，
jrun 能转成整数时转成整数。public 模式的上限取 `max_jobs_per_projset`，idle
模式取 `max_idle_jobs_per_projset`。这两个 key 名字里带 `projset`，但语义是
**每个共享队列各自的**上限（同一个数字套用到该模式下的每个共享池），不是整个项目集
的总作业数；`jrun queues` 的 RUN/LIMIT 列就是按这个口径显示的（行内 running 对该行
的上限）。

```json
{
  "items": [
    {"configKey": "max_jobs_per_projset", "configValue": "4"},
    {"configKey": "max_idle_jobs_per_projset", "configValue": "8"}
  ]
}
```

在 `jrun queues` 中，job-count 和 config 只用于展示；任一失败时仍会打印队列
列表，RUN/LIMIT 显示为 `-`。

共享队列的 `priority` 是固定的：公共队列只接受 `high`，闲时队列只接受 `low`，
其他值会被 `experiment modify` 拒绝（`QueueCategoryPriorityMismatch`：“This queue
category only accepts priority「high」/「low」”，2026-11-24 两者都已实测；专属队列不
限制）。jrun 对没写 `priority` 的公共/闲时任务自动写入要求的值
（`models.CATEGORY_PRIORITY`），写了冲突的值则在提交前报配置错误。注意 modify 会
克隆实验中第一个 config 作模板，所以不写这个值时会继承模板的 priority，换类别提交
就会被拒。

`queue_name: auto` 的提交和 scheduler 会把两者合起来算剩余名额
（`PlatformAPI.shared_queue_budgets()`）：对每个共享队列分别算
剩余 = 该队列上限 − (`runningCount` + `queueingCount`)，按 public/idle 模式分别
计算；某个队列没有配置上限（或该模式没有上限）时该队列视为不限。返回值形如
`{("QUEUE_CATEGORY_IDLE", "Public-Pool-NVIDIA-V100"): 3}`，落位和 scheduler 都只
看作业所在队列的条目。
auto 分配（`placement.py`）在此基础上，结合 queue/select 和共享池列表（默认取自
shared-queue/job-count，见 §17）返回的空闲卡数（`queue_free_resources`）为每个任务选择队列；公共空闲卡只给 public
任务用，idle 任务不看也不消耗它。scheduler 每轮轮询前读取一次剩余名额，作业所在队列
名额为 0 时不启动该任务；读取失败时直接尝试 `job run`。

---


## 18. 任务运行时环境变量（实测）

2026-11-24 用一个探测任务实测：jrun 提交到闲时 `Public-Pool-NVIDIA-V100`，单节点、
0 卡，镜像 `harbor.baai.ac.cn/llm-safety-center/enviroments:agents-v1.0.0`，
任务把 `env` 写到共享存储。下表只列平台注入的变量；`CUDA_VERSION`、
`NCCL_VERSION`、`VLLM_*`、`UV_*`、`PIP_INDEX_URL`、`HOME` 等来自镜像，换镜像会变，
不要依赖。

| 变量 | 实测值 / 含义 |
|---|---|
| `AIRS_WORKLOAD_TYPE` | `experiment`（实验任务）；开发环境（workspace）中为 `workspace` |
| `AIRS_EXPERIMENT` | `job` |
| `AIRS_EXPERIMENT_ID` | 所属实验 UUID |
| `AIRS_WORKSPACE_ID` | 只在开发环境中存在，实验任务中没有 |
| `HOSTNAME` | `job-<job UUID>-master-0`；没有单独的 job ID 变量，只能从这里解析 |
| `MASTER_ADDR` / `MASTER_PORT` | master pod 主机名 / `23456` |
| `RANK` / `WORLD_SIZE` | 单节点实测为 `0` / `1` |
| `PET_NNODES` / `PET_NODE_RANK` / `PET_WORLD_SIZE` | torchrun（`torch.distributed.run`）读取的节点数 / 节点序号 / 节点总数，单节点为 `1` / `0` / `1` |
| `PET_MASTER_ADDR` / `PET_MASTER_PORT` | 同 `MASTER_ADDR` / `MASTER_PORT`，供 torchrun 使用 |
| `PET_NPROC_PER_NODE` | `auto`：不写 `--nproc_per_node` 时 torchrun 按可见 GPU 数启动进程 |
| `NVIDIA_VISIBLE_DEVICES` | 0 卡任务实测为 `all` |
| `PATH` | 前置 `/client-tools` |

jrun 写入的变量也会出现在任务环境中（实测）：config 的 `envs:` 写入
`hyper_parameter`，平台把它们作为环境变量注入；`queue_name: auto` 分配后的任务
还带有 `JRUN_QUEUE_NAME`、`JRUN_ACCELERATOR_MODEL`、`JRUN_ACCELERATOR_COUNT`。

平台不提供：job ID 变量、队列名、卡型和卡数（因此 jrun 对 auto 任务注入
`JRUN_*`）。0 卡任务的镜像里没有 `nvidia-smi`。多节点任务的 `RANK`/`PET_*`
取值尚未实测，预期是每个节点不同的节点序号。

---


## 附：jrun 接口使用对照表

| 接口 | 原始方法（`jiuding/rest.py`） | jrun 逻辑（`api.py` 等） | 用途 |
|---|---|---|---|
| `POST /users/token/exchange` | `exchange_token` / `compute_signature` | — | AK/SK 换 Token |
| `GET /users/token/userinfo` | `get_userinfo` | `_current_user` / `whoami` | 取 `creatorId`（建/删实验前）；`jrun login` 校验；`jrun whoami`；远程服务以调用者 token 验证身份 |
| `POST /projsets/select-joined` | `projsets_select_joined` | `list_joined_projsets` / `resolve_project_context` / `whoami` | projset 上下文补全；`project_set_name`/`project_name` → ID；远程服务检查调用者是否已加入项目集 |
| `POST /queue/select` | `queue_select` | `list_queues` / `list_category_queues` / `find_queue` / `queue_free_resources`；`placement.py` `collect_candidates` | `jrun queues`、队列名→ID 解析、空闲配额、调度策略、auto 选队列的专属候选 |
| `POST /shared-queue/list` | `shared_queue_list` | `list_shared_queues(all_pools=True)`（仅 `jrun queues --all`）；远程服务以调用者 token（idle 视角）检查资源池可见性 | 不带 `projsetId` 的全部资源池（`--all`）；该接口只返回 `visibleProjsets` 内的池子，所以不作默认资源池来源 |
| `POST /shared-queue/job-count` | `shared_queue_job_count` | `list_shared_queue_job_counts` / `list_shared_queues`（默认）/ `shared_queue_budgets` / `shared_waiting`；`placement.py` `collect_candidates` | 共享资源池列表（每行 `queue` 即队列对象；idle 模式返回全部池子）与卡型、配额、集群/可用区；本项目集运行/排队数（RUN 列、剩余提交名额）；所有项目集的等待数（WAITING 列、auto 避开 FIFO 排队；闲时池的等待从 job/select 的 Scheduling 行读） |
| `POST /shared-queue/config` | `shared_queue_config` | `shared_queue_limits` / `shared_queue_budgets` | 公共/闲时每个共享队列的上限；剩余提交名额 |
| `POST /job/cancel` | `job_cancel` | `cancel_job` | `PlatformClient.job_stop()`（`jrun job stop`、覆盖前停止旧 job） |
| `POST /job/archive` | `job_archive` | `archive_job` | `PlatformClient.job_cancel()`（`jrun job remove` 归档已结束的 job） |
| `POST /job/select` | `job_select` | `experiment_jobs` / `experiment_jobs_all`（按实验）；`queue_waiting_count` / `queue_waiting_jobs` / `dedicated_waiting_jobs`（按队列）；`job_info`（按 `jobId`）；`find_started_job` | `jrun experiment jobs`；`job status` 状态刷新；专属队列排队数（WAITING 列、auto 避开 FIFO 排队） |
| `POST /workspaces/select` | 未使用 | — | — |
| `POST /experiment` | `experiment_create` | `create_experiment` | `jrun experiment create` / submit 自动建实验（含 `storageInfo`） |
| `POST /job` | `job_create` | `start_job` | `PlatformClient.run_config()`：启动实验里已安装的一个 config（`jobOrigin: JOB_ORIGIN_CLI`） |
| `POST /experiment/select` | `experiment_select` | `get_experiment` / `list_experiments` / `find_experiment_by_name` | `jrun experiment list`、按名称查实验、submit 读取实验文档（一次） |
| `PUT /experiment/{id}` | `experiment_update` | `update_experiment` | `PlatformClient.modify_configs` 全量替换 `advanceConfigInfos`；`remove_configs` 删除 config |
| `POST /approval/project-ownership/tree` | `approval_ownership_tree` | `ownership_tree` / `ownership_items` / `resolve_ownership` | `jrun ownership`；submit 时把 `run_options.ownership` 解析成 `approvalInfo.ownership`；远程服务校验审批事项 |
| `POST /experiment/delete` | `experiment_delete` | `delete_experiment` | `jrun experiment delete`（归档语义） |
| `POST /job-snapshots/select` | `job_snapshots_select` | `job_snapshots` / `job_snapshots_all` | `jrun gpu-usage` |

认证来源优先级（`jiuding/rest.py` `_resolve_token`）：`token=` 参数 / `AIRS_TOKEN`
环境变量（现成 token，直接用；远程服务以此让 jrun 以调用者身份查询）→
`AIRS_AK`/`AIRS_SK` 环境变量 → `~/.jrun/auth.json`（`jrun login`）→
`/etc/accesskey/{user-ak,user-sk}`（base64，k8s secret 挂载）→ `/tmp/.airs/.token`
（九鼎 pod 上的旧 token 缓存，直接用；`LEGACY_TOKEN_FILE`）。由 AK/SK 换得的 token
记录 `expiresIn`，在到期前 5 分钟重新换取（长期运行的进程，如远程服务）；
直接使用的 token 不做过期处理。

HTTP 实现注意：一律绕过环境代理（`ProxyHandler({})`），否则平台访问会失败。

---

## 附：平台枚举值

jrun 侧的定义在 `jiuding/enums.py`（本节与它保持一致）：平台接口收发的是**枚举名**
或这里的数字码，不会认识 jrun 自己的状态词。

### 任务状态（`JobState`）

`job/select` 的 `status` 是名称字符串；`job_state` 过滤条件、`states` 历史串里的
`State`、`job-snapshots/select` 的 `state`/`stateName` 是数字码。jrun 用
`JobState.NAMES` 把数字码转成名称，字符串只做首字母大写
（`platform._normalize_status()`）。

| 码值 | 名称 | 含义 | jrun 归类 |
|---|---|---|---|
| 0 | Pending | 已提交，等待调度分配资源 | 活跃；唯一计入排队数的状态 |
| 1 | Running | 运行中 | 活跃 |
| 2 | Succeed | 正常结束 | 终态 |
| 3 | Failed | 失败结束 | 终态 |
| 4 | Cancelled | 被取消（归档后） | 终态 |
| 5 | Starting | 资源已分配，容器启动中 | 活跃 |
| 6 | Scheduling | 已进入调度，资源已计入 quota | 活跃；公共池不计入排队数，闲时池算等待 |
| 7 | Stopped | 被停止 | 终态 |
| 8 | Migrating | 迁移中（未实测；jrun 不特殊处理） | 不在活跃/终态集合内 |
| 9 | Approving | 公共池任务等待审批 | 活跃 |
| 10 | Rejected | 审批被拒（未实测；jrun 不特殊处理） | 不在活跃/终态集合内 |

公共池排队数（`jrun queues` 的 WAITING 列、auto 选队列的 FIFO 判断）使用的是
`JobState.WAITING = (Pending,)`。Scheduling 的任务已计入 quota，不算公共排队（2026-12-03 核实，见
shared-queue/job-count 一节）；闲时池没有排队阶段，Scheduling 的闲时任务就是等待
（见 shared-queue/job-count 一节的 `shared_waiting`）。专属队列的排队数还会去掉 `priority: low` 的可抢占任务
（`dedicated_waiting_jobs()`，见第 4 节「按优先级的配额与占用」）。

jrun 自己的状态词表在 `models.py`，与上表不是一一对应：

- `ACTIVE_STATUSES`（= `STOPPABLE_STATUSES`，可停止）：`Submitted`、`Approving`、
  `Running`、`Pending`、`Queued`、`Starting`、`Scheduling`。
- `TERMINAL_STATUSES`：`Completed`、`Succeed`、`Failed`、`Stopped`、`Cancelled`。

其中 `Submitted` 是 jrun 刚起任务、还没读到平台状态时写入追踪记录的过渡值；
`Queued` 是 scheduler 本地挂起（`queued-<id>`）的 config，平台上并不存在；
`Completed` 只是 jrun 终态集合里的兼容别名，`JobState` 没有这个码。`Migrating` 和
`Rejected` 既不活跃也不算终态：`jrun job status` 原样显示，`jrun job remove` 不会
主动停它们。

### 调度策略（`ScheduleStrategy`）

`queue/select` 每行带 `scheduleStrategy` 数字码，决定队列如何从排队任务里挑下一个。

| 码值 | 名称 | 含义 |
|---|---|---|
| 0 | FIFO | 严格先进先出：队首任务配额不足时，后面的也不再尝试 |
| 1 | Traverse | 遍历所有排队任务，配额不足的跳过、后面的继续 |
| 2 | Smart | 高内部优先级的任务走 FIFO，其余走 Traverse |
| 3 | SHARED | 共享队列（公共/闲时资源池），不在调度器注册，按 FIFO 处理 |

jrun 只用它判断「队列里已有排队任务是否挡住新任务」（`enums.blocks_on_waiting()`）：
只有 Traverse 放行；Smart 按 FIFO 算（排队的任务可能内部优先级更高）；缺失或未知值
也按 FIFO。被挡住的专属队列不参与 auto 的 start，只在 queue/wait 阶段按等待数排序
（`placement.py`）。
