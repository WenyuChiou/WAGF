# 系統理論與架構詳解 (System Theory & Architecture Master Map)

![WAGF 框架：Context Builder 把狀態、記憶和可選的行動交給 LLM agent；agent 提出用水行動；Parser 和 Validator 檢查，沒通過就連同規則的回饋退回；最後的行動在環境裡執行，水文事件和行動結果進入記憶與反思；Auditor 記錄每一步](../architecture.png)

這份文檔詳細解釋了框架中使用的每一個**專有名詞 (Term)**、其背後的**學術理論 (Theory)**、對應的**程式模組 (Module)**，以及整個系統是如何串聯運作的。

---

## 1. 名詞與理論詳解 (Detailed Dictionary)

### 1.1 可得性捷思與遺忘曲線 (Availability Heuristic & The Forgetting Curve)

- **理論**：心理學概念 (**Tversky & Kahneman, 1973**)。人類判斷事件機率是看想起它的難易度，而非統計數據。記憶隨時間呈指數級衰減 (**Ebbinghaus, 1885**)。
- **對應模組**：`HumanCentricMemoryEngine` (v1 模式)
- **實作方式**：
  - **重要性評分 (I)**：基於情緒與來源可靠度的 [0, 1] 標準化評分。
  - **衰減函數**：`S = I × e^(-λt)`。創傷性事件因 I 高，在腦中保持「可得性」的時間遠長於日常瑣事。

### 1.2 情境依賴記憶 (Context-Dependent Memory)

- **理論**：當檢索時的情境（Context）與編碼時的情境吻合時，記憶檢索效率會顯著大幅提升 (**Godden & Baddeley, 1975**)。
- **對應模組**：`HumanCentricMemoryEngine` (v2 模式)
- **實作方式**：
  - **情境分數 (C)**：當前環境標籤與記憶標籤的二元匹配 {0, 1}。
  - **加權檢索**：`S = Wr×R + Wi×I + Wc×C`。即使是十年前的老記憶，只要環境匹配，就會被重新喚醒。

### 1.3 雙系統理論與主動推理 (Dual-Process Theory & Active Inference)

- **理論**：人類認知在快速直覺的「系統一」與慢速分析的「系統二」之間平衡 (**Kahneman, 2011**)。這種切換由「驚奇感」或「預測誤差 (PE)」驅動，當預期被違背時，大腦才會分配更多認知資源 (**Friston, 2010**)。
- **對應模組**：`UniversalCognitiveEngine` (v3 「驚奇引擎」)。這是研究用引擎：只有多 agent 洪水範例能建立它，`python -m broker.run` 不接受。
- **實作方式**：
  - **日常模式 (PE < θ)**：執行 v1 (系統一/習慣)。節省算力。
  - **驚奇模式 (PE ≥ θ)**：執行 v2 (系統二/深思)。強制啟動情境感知檢索。

### 1.4 可配置的推論邏輯 (Configurable Reasoning - e.g., PMT)

- **核心概念**：這是一個**可抽換的理論插槽 (Theory Slot)**。
  - **行為財務學**：可換成 **展望理論 (Prospect Theory)**，要求代理人展現「損失規避」。
- **對應模組**：`AgentValidator` (雙層驗證機制)。

### 1.5 有限理性 (Bounded Rationality)

- **理論**：代理人的理性受限於資訊、時間和認知能力 (**Simon, 1957**)。
- **對應模組**：**治理層 (Governance Layer)**。

### 1.6 元認知與反思 (Metacognition & Reflexion)

- **理論**：學習不僅發生在行動中，更發生在對行動的反思中 (**Shinn et al., 2023**)。
- **對應模組**：`ReflectionEngine`。

---

## 2. 從發生的事到下一次的 prompt

這是上圖裡從 Environment 經過 Memory & Retrieval 到 Context Builder 的那一段。洪水和灌溉範例用 `HumanCentricMemoryEngine`，做法是：

1. 一個事件，或 agent 自己的行動和結果，存成一筆記憶，帶著 0 到 1 的重要性。
2. 每一筆都進近期記憶。重要的也可能進長期記憶，在那裡隨時間變弱。
3. 下一次的 prompt 拿到最近幾筆，加上長期記憶裡最強的幾筆。
4. 如果開了反思，語言模型會整理這些記憶，整理出的心得也存成一筆記憶。

設定方式：[記憶與檢索系統](memory_components_zh.md)。

## 3. 模組對照表 (Mapping Table)

| 理論 (Theory)                 | 程式模組 (Code)    | 檔案位置 (File)        | 作用 (Function)                       |
| :---------------------------- | :----------------- | :--------------------- | :------------------------------------ |
| **Availability Heuristic**    | **記憶引擎 (v1)**  | `broker/components/memory/engines/humancentric.py` | `HumanCentricMemoryEngine` (Legacy)   |
| **Context-Dependent Memory**  | **記憶引擎 (v2)**  | `broker/components/memory/engines/humancentric.py` | `HumanCentricMemoryEngine` (Weighted) |
| **Dual-Process / Active Inf** | **驚奇引擎 (v3，研究用)**  | `broker/components/memory/universal.py` | `UniversalCognitiveEngine.retrieve`   |
| **PMT / 理性推論**            | **思考驗證器**     | `broker/validators/agent/agent_validator.py` | `AgentValidator.validate`             |
| **Bounded Rationality**       | **規則與重試**     | `broker/core/skill_broker_engine.py` | `SkillBrokerEngine.process_step`      |
| **認知限制 (Cognitive Constraints)** | **記憶容量**  | `broker/memory/config/cognitive_constraints.py` | `CognitiveConstraints.get_memory_count` (Miller 1956 / Cowan 2001) |
| **Reflexion**                 | **反思引擎**       | `broker/components/cognitive/reflection.py` | `ReflectionEngine.reflect`            |
| **Prompt 組合**               | **ContextBuilder** | `broker/components/context/builder.py` | `ContextBuilder.format_prompt`        |

---

## 4. 系統運作流程 (How it Works Together)

這是一個代理人 (Agent) 在模擬環境中做出決策的**完整生命週期**，展示了所有模組如何協作：

### 步驟 1：感知與回想 (Perception & Recall)

- **情況**：第 5 年，外面下大雨。
- **回想**：prompt 拿到最近幾筆記憶，加上長期記憶裡最強的幾筆。第 2 年的大水存進來時重要性很高，過了三年仍可能在其中。
- **效果**：agent 做決定時看得到那次大水，而不只是之後平靜的幾年。

### 步驟 2：思考 (Reasoning with PMT)

- **Context Builder**：組合 Prompt：「你是 Agent 001，外面下雨，你記得以前淹過水。請決定行動。」
- **LLM (Gemma)**：開始思考。
  - _Draft 1_: "我覺得沒差，睡覺。" -> **Validator 攔截** (沒有評估威脅)。
  - _Retry_: "根據 PMT，外面下雨 + 我有創傷記憶 = **高威脅**。但我存款夠 = **高應對能力**。" -> **Validator 通過**。

### 步驟 3：行動 (Action)

- **LLM**：決定輸出 Action: `buy_insurance`。
- **Simulator**：執行扣款，更新狀態。

### 步驟 4：反思與語意記憶 (Reflection / Semantic)

- **Path A**："Year 5: Bought Insurance due to fear." -> 存入 Raw Log。
- **一年結束**：Reflection Engine 讀取日誌，LLM 總結：「我發現保險能讓我安心，即使要花錢。」
- **Path B**：這條「心得」被存入長期記憶，作為明年的決策依據。

---

## 5. 通用性與領域適配 (Universality & Domain Adaptation)

本框架是**可移植的中介軟體**，只要修改 YAML 設定檔即可適配不同領域。

**跨領域對照表**

| 認知層 (Layer)      | 水文學 (Current)      | 消費者行為 (Retail) | 行為財務學 (Finance)           |
| :------------------ | :-------------------- | :------------------ | :----------------------------- |
| **理論模型**        | **PMT** (保護動機)    | **TPB** (計畫行為)  | **Prospect Theory** (展望理論) |
| **關鍵字 (Memory)** | `["flood", "trauma"]` | `["scam", "waste"]` | `["crash", "loss"]`            |
| **思考規則**        | "評估威脅與應對"      | "評估CP值與口碑"    | "與參考點比較損益"             |
| **社會訊號**        | 鄰居是否墊高          | 網紅是否推薦        | 市場恐慌指數 (FOMO)            |

**如何操作？**

您只需要修改 `agent_types.yaml` 的 `emotion_keywords` 和 `thinking_rules` 即可。系統核心代碼 (**System Execution Layer**) 完全不需要更動。這一點證明了本研究貢獻在於「架構」而非單一案例。
