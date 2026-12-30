# CampusPulse（校园脉冲）

> **多模态校园碎片通知解析与个人行动 Agent**  
> 解决大学生在十余个群聊与公众号之间漏看 DDL、忽略隐含前置流程、课表撞车与查校规被大模型幻觉误导的核心痛点。

![CampusPulse 主界面](screenshots/campuspulse_home.jpg)

## 核心特性

1. **多模态通知结构化抽取与隐含前置倒推（`services/vlm_extractor.py`）**
   - 支持粘贴群聊消息、长通知或上传通知截图，自动提取标题、类别、面向对象、核心 DDL、起止时段、地点及所需材料。
   - 自动识别“提前 1 个工作日找辅导员签字”“提前 2 天联系导师审阅”等隐含前置步骤，按工作日/小时自动倒推子任务截止时间。
   - 自动识别水群广告、二手转让及非本年级/非本学历通知并静默折叠，减少打扰。
2. **个人校园画像匹配与日程冲突预警（`services/profile_matcher.py`）**
   - 结合年级、学历、专业大类、GPA、第二课堂学分及个人固定课表，输出 `RELEVANT` / `CONDITIONAL` / `IRRELEVANT` 三级判定。
   - 自动诊断 GPA 与二课学分缺口，并在活动时段与固定必修课/实验课冲突时触发红色预警。
3. **纯 Python 中文 BM25 动态校规 RAG 与防幻觉拒答护栏（`services/rule_rag.py` + `services/hallucination_guard.py`）**
   - 内置 8 条典型高校规章切片，支持上传本校 `.txt`/`.md` 规章文件实时切片重建索引。
   - 回答强制绑定条款出处（`source_ref`）；对知识库未收录的超纲问题执行诚实拒答，杜绝编造政策。
4. **主动行动工具链（`services/action_tools.py`）**
   - 一键导出符合 **RFC 5545** 标准的 `.ics` 日历文件（含 `VALARM` 提前提醒）。
   - 一键生成辅导员签字预约、时间冲突缓测申请等沟通草稿及可打印的本周行动清单。
5. **双模式零外链工程底座**
   - 纯原生 HTML/CSS/Vanilla JS 前端，零外部 CDN 依赖；默认 `DEMO_MODE=true` 零 API Key 即可离线运行与复现评测，也支持通过 `.env` 热切换 OpenAI 兼容 LLM/VLM（DeepSeek、Qwen-VL、Gemini 等）。

## 离线基准评测指标（`eval/run_benchmark.py`）

在默认离线可复现模式（`DEMO_MODE=true`）下运行自动化基准盲测（详见 `eval/benchmark_report.json`）：

| 评测维度 | 指标结果 |
|---|---|
| DDL 抽取准确率 | **100.00%** |
| 隐含前置关键词召回率 | **100.00%** |
| 个人画像相关性分类准确率 | **100.00%** |
| 水群与无关通知误推率（FPR） | **0.00%** |
| 固定日程冲突检测准确率 / 召回率 | **100.00% / 100.00%** |
| 校规 RAG 已知问题 Top-1 命中率 | **100.00%** |
| 超纲问题防幻觉诚实拒答率 | **100.00%** |

![CampusPulse 评测看板](screenshots/campuspulse_eval.jpg)

## 快速开始

### 1. 安装依赖

需要 Python 3.10+：

```bash
pip install -r requirements.txt
```

### 2. 启动服务

Windows 可直接双击 `run.bat`，或在命令行运行：

```bash
python main.py
```

启动后访问：<http://127.0.0.1:8001>

### 3. （可选）接入云端 LLM / VLM

复制 `.env.example` 为 `.env`，将 `DEMO_MODE` 设为 `false` 并填入 OpenAI 兼容接口地址与 API Key：

```env
DEMO_MODE=false
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_API_KEY=your_api_key
REASONING_MODEL=deepseek-chat
VLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
VLM_API_KEY=your_vlm_key
VLM_MODEL=qwen-vl-plus
```

### 4. 运行自动化评测

```bash
python eval/run_benchmark.py
```

## 项目结构

```text
CampusPulse/
├── main.py                    # FastAPI 主入口与静态页面托管（端口 8001）
├── config.py                  # 双模式配置加载器
├── database.py                # SQLite 持久化层
├── models.py                  # Pydantic 数据模型
├── services/                  # 核心服务（抽取/画像匹配/BM25 RAG/防幻觉/行动工具）
├── data/                      # 种子通知与种子校规数据
├── eval/                      # 4 维自动化基准测试与报告
├── static/                    # 零外链纯原生前端
├── docs/                      # 项目计划书与作品设计说明书
└── screenshots/               # 系统运行截图
```
