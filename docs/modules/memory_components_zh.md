# 元件：記憶與檢索系統

**語言： [English](memory_components.md) | [中文](memory_components_zh.md)**

**記憶與檢索系統** 是代理人過去經驗與當前決策之間的認知橋樑。在本框架中，我們明確地將 **Memory（儲存）** 與 **Retrieval（存取控制）** 解耦，以確保在高資訊密度下仍能維持理性決策。

---

## 一次執行用哪個引擎

| `global_config.memory` 的設定 | 誰在用 | 進到 prompt 的內容 |
| :--- | :--- | :--- |
| `engine_type: window` | `python -m broker.run` 的預設 | 最近幾筆記憶 |
| `engine_type: humancentric`、`ranking_mode: legacy` | 洪水和灌溉範例 | 最近幾筆（`window_size`）加上長期記憶裡最強的幾筆（`top_k_significant`） |
| `engine_type: humancentric`、`ranking_mode: weighted` | 多 agent 洪水範例 | 分數最高的幾筆：`S = W_r*R + W_i*I + W_c*C`（新鮮度、重要性、情境相符） |

`legacy` 只是設定值的名稱，這個模式仍在使用，沒有棄用。

下文的「v1」指 `legacy`，「v2」指 `weighted`。「v3」和「v4」是早期的
實驗，已由 v2 加上可選的 plugin 取代，`python -m broker.run` 不提供。

---

## 1. 記憶生命週期：從感知到提示詞

以下以單一事件為例，說明記憶如何被儲存與檢索：

### Step 1: 記憶系統、評估與符號字典

#### **A. 記憶系統的策略比較**

| 特徵 | v1：舊式（習慣） | v2：加權（理性） | v3：通用（切換） | v4：符號（完形） |
| :--- | :--- | :--- | :--- | :--- |
| **檢索邏輯** | **顯著性導向** | **統一評分** + 共鳴 + 干擾 | **驚奇驅動閘門** | **簽章導向** |
| **核心公式** | `S(t) = I × e^(-λt)` | `S = Wr×R + Wi×I + Wc×C + Wrel×Rel - Wint×Int` | `PE = |Reality - Expectation|` | `S = 1 - P(Signature)` |
| **設計哲學** | **可得性捷思** | **情境相關性** + 認知干擾 | **主動推理** | **有限理性** |
| **目標** | 記住「近期衝擊」 | 記住「相關歷史」；遺忘已被取代的資訊 | **習慣**直到**驚奇** | **情境**而不犧牲效能 |
| **狀態** | 使用中（`ranking_mode: legacy`） | 使用中（`ranking_mode: weighted`） | 已棄用（改用 v2 + plugin） | 已棄用（改用 v2 + plugin） |

#### **B. 參數與符號字典（0.0至1.0）**

| 符號 | 元件/參數 | 預設 | 定義 |
| :--- | :--- | :--- | :--- |
| **R** | **新鮮度分數** | (計算) | `1 - (age / max_age)`，越新越高 |
| **I** | **重要性分數** | (計算) | `I_initial × e^(-λt)`，衰減強度 |
| **C** | **情境分數** | (計算) | 記憶標籤與當前提示詞的二元匹配 |
| **PE** | **預測誤差** | (計算) | 驚奇度（現實 vs. 預期） |
| **λ** | **衰減率** | 0.1 | 遺忘速度 |
| W_rec | **新鮮權重** | 0.3 | 提示詞中新鮮度的權重 |
| W_imp | **重要權重** | 0.5 | 歷史重要性的權重 |
| W_ctx | **情境權重** | 0.2 | 情境相關性的權重 |
| W_rel | **相關權重** | 0.0 | 查詢與記憶的關鍵字重疊權重（P2） |
| W_int | **干擾權重** | 0.0 | 逆向干擾懲罰權重（P2） |
| γ | **干擾上限** | 0.8 | 最大干擾懲罰（保留部分檢索） |
| I_gate | **固化閾值** | 0.6 | 進入長期記憶的最小強度 |
| P_burn | **固化機率** | 0.7 | 通過閾值後，以 P_burn × I 的機率固化 |

#### **C. 重要性計算邏輯（I 的推導）**

重要性不是隨機的，而是**情緒權重**與**來源可信度**的乘積：

```
I_initial = W_emotion × W_source
```

---

## 2. 實際案例：家戶代理人記憶檢索追蹤

**當前情境（第 11 年）**：氣象局已發布**紅色警報**，預報極端降雨與河川洪水風險。

> **當前標籤**：`[Flood, Danger, Rain]`

代理人在長期記憶中保留兩筆事件：

- **記憶 A（災難）**：「第 1 年：洪水潰堤，地下室淹了 2 呎，家具全毀，非常可怕。」
  - **參數**：I_initial=1.0、Age=10、Tags=`[Flood]`
- **記憶 B（日常）**：「第 10 年：氣象晴朗，下午在後院園藝，是平靜的一天。」
  - **參數**：I_initial=0.1、Age=1、Tags=`[Routine]`

---

#### **Model v1：習慣型代理人（Habit）**

v1 只關注顯著性：`I × e^(-λt)`。

1. **記憶 A 分數**：$1.0\cdot e^{-(0.1\times10)}=0.36$
2. **記憶 B 分數**：$0.1\cdot e^{-(0.1\times1)}\approx0.09$
3. **結果**：災難記憶逐漸衰減，前景被大量日常記憶佔據
4. **行動**：代理人忽略警報，「常態偏誤」主導

---

#### **Model v2：理性型代理人（Deliberate）**

v2 使用 `S = (R × Wr) + (I × Wi) + (C × Wc) + (Rel × Wrel) - (Int × Wint)`。
預設 Wr=0.3, Wi=0.5, Wc=0.2, Wrel=0, Wint=0 時簡化為經典公式。

1. **記憶 A（災難）**
   - **計算**：$(R=0.0\times0.3)+(I=0.36\times0.5)+(C=1.0\times0.2)=0.38$
   - **原因**：與「Flood」情境匹配，C=1.0
2. **記憶 B（日常）**
   - **計算**：$(R=0.9\times0.3)+(I=0.09\times0.5)+(C=0.0\times0.2)=0.315$
   - **原因**：新鮮度高但無情境匹配
3. **結果**：$0.38>0.315$，災難記憶勝出
4. **行動**：立即購買洪水保險！

---

## 2b. v2-next：認知創新（P0-P2）

v2 引擎經歷三輪增強，成為自足的認知記憶系統，在大多數場景下不再需要 v3/v4 外層包裝。

### P0 — 關鍵 Bug 修復

- **雙儲存隔離**：固化記憶現在使用 `deepcopy` 存入長期記憶，防止共用引用導致的意外修改。
- **記憶容量限制**：新增 `max_working` / `max_longterm` 參數，搭配智慧驅逐策略（工作記憶優先移除已固化項目；長期記憶驅逐最低重要性項目）。預設 0（不限制）以保持向後相容。

### P2 — 三項檢索創新

#### 情境共鳴（Rel）

提供檢索查詢時，每筆記憶會計算**關鍵字重疊分數**（overlap coefficient）：

```
Rel = |Q ∩ M| / min(|Q|, |M|)
```

其中 Q 和 M 分別是查詢和記憶內容的關鍵字集合（移除停用詞後）。設定 `W_relevance > 0` 啟用。

**參考文獻**：Park et al. (2023) 相關性維度；Tulving (1972) 編碼特異性原則。

#### 干擾式遺忘（Int）

較新且內容相似的記憶會**逆向抑制**舊記憶的檢索，模擬認知科學中的逆向干擾效應：

```
Int = min(max_over_newer(Rel(m, m')) × γ, γ)
```

其中 γ 為干擾上限（預設 0.8）。設定 `W_interference > 0` 啟用。

**參考文獻**：Anderson & Neely (1996)；Wixted (2004)。

#### 決策一致性驚奇（DCS Plugin）

基於代理人自身行動歷史的**領域無關**驚奇策略。與 EMA（需要刺激變數）或 Symbolic（需要感測器配置）不同，DCS **不需要任何領域設定**：

- **Unigram 模式**：`Surprise = 1 - P(action | history)`，含 Laplace 平滑
- **Bigram 模式**：`Surprise = 1 - P(action | prev_action)`，偵測轉移異常

位於 `broker.memory.strategies.DecisionConsistencySurprise`（`broker/memory/strategies/decision_consistency.py`）。

**參考文獻**：Itti & Baldi (2009) 貝葉斯驚奇；Sun et al. (2016) KISS 原則。

### P1 — SurprisePlugin 介面

v2 引擎現在接受可選的 `surprise_strategy` 參數，以 4 個輕量方法取代 v3/v4 重型包裝（約 680 行）：

| 方法 | 回傳 | 用途 |
| :--- | :--- | :--- |
| `observe(obs)` | `float` | 將觀測送入 plugin，取得 surprise [0-1] |
| `get_cognitive_system()` | `str` | 根據喚醒度回傳 `"SYSTEM_1"` 或 `"SYSTEM_2"` |
| `reset_surprise()` | `None` | 重置 plugin 狀態（新 episode 用） |
| `get_surprise_trace()` | `dict` | 取得 plugin 的 XAI 追蹤資料 |

未掛載 plugin 時，所有方法回傳安全預設值（0.0 / SYSTEM_1 / None）。

---

## 3. v3：通用記憶（驚奇引擎）

> **棄用提示**：v3 已被 v2 + SurprisePlugin（P1）取代。請改用 `HumanCentricMemoryEngine(surprise_strategy=EMASurpriseStrategy(...))`。

v3 是認知架構的「控制器」，負責模型**喚醒迴路**，決定何時採用習慣（v1）或理性（v2）。

### 3.1 喚醒迴路機制

1. **感官輸入（Reality）**：`flood_depth=2.0m`
2. **內部預期（Expectation）**：`flood_depth=0.1m`（EMA）
3. **驚奇（PE）**：$|2.0-0.1|=1.9$
4. **切換**：若 PE ≥ 0.5，進入 **System 2**

---

## 4. v4：符號架構（Symbolic Context）

> **棄用提示**：v4 已被 v2 + SurprisePlugin（P1）取代。請改用 `HumanCentricMemoryEngine(surprise_strategy=SymbolicSurpriseStrategy(...))`。

### 4.1 為何需要符號？

- **v3 的問題**：單一閾值過於脆弱
- **向量嵌入的問題**：計算成本過高
- **v4 解法**：以**符號簽章**兼顧情境靈活性與 O(1) 速度

### 4.2 機制

1. **感測器**：偵測 `FLOOD:HIGH`、`PANIC:LOW`
2. **簽章**：`Hash("FLOOD:HIGH|PANIC:LOW")`
3. **驚奇**：`S = 1 - P(Signature)`

### 4.3 案例：溫水煮蛙追蹤

| 年份 | 事件 | 簽章 | 機率 (P) | 驚奇 (S) | 系統 | 行動 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Y1** | **首次洪水** | `FLOOD:HIGH` | 0.0 | **1.0** | **System 2** | **購買保險** |
| **Y2** | 再次洪水 | `FLOOD:HIGH` | 0.5 | 0.5 | System 1 | 習慣續保 |
| **Y3** | 再次洪水 | `FLOOD:HIGH` | 0.66 | 0.33 | System 1 | 麻木 |
| **Y4** | 再次洪水 | `FLOOD:HIGH` | 0.75 | 0.25 | **System 1** | **不作為** |
| **Y10** | **新情境** | `FLOOD:HIGH`+`NEIGHBOR:ELEVATING` | 0.0 | **1.0** | **System 2** | **墊高** |

> **要點**：Y4 雖然風險高，驚奇卻很低，代理人會「習慣化」。新情境才會喚醒。

---

## 5. 相關元件

- **[Reflection Engine（反思引擎）](reflection_engine.md)**
- **[Simulation Engine（模擬引擎）](../modules/simulation_engine.md)**

### 5.1 認知限制（記憶容量）

控制工作記憶容量，避免過多事件湧入提示詞。

`CognitiveConstraints`（`broker/memory/config/cognitive_constraints.py`）根據喚醒程度決定可檢索的記憶數量：

- **System 1（低喚醒）**：5 筆近期記憶（Cowan 2001：4 +/- 1）
- **System 2（高喚醒）**：7 筆近期記憶（Miller 1956：7 +/- 2）
- **補充**：+2 筆高重要性長期記憶（不受喚醒限制）

| 設定檔 | System 1 | System 2 | 工作容量 | 適用場景 |
| :--- | :--- | :--- | :--- | :--- |
| `MILLER_STANDARD` | 5 | 7 | 10 | 建議預設 |
| `COWAN_CONSERVATIVE` | 3 | 5 | 7 | 資源受限 |
| `EXTENDED_CONTEXT` | 7 | 9 | 15 | 複雜推理 |
| `MINIMAL` | 3 | 4 | 5 | 小型模型 |

`get_memory_count(arousal)` 在兩系統間做平滑插值，而非硬切換。

### 5.2 進階擴充（broker/memory/）

以下擴充模組位於 `broker/memory/` 套件：

- **決策一致性驚奇**（`broker/memory/strategies/decision_consistency.py`）：領域無關的行動歷史驚奇。**已整合**至 P1 SurprisePlugin 介面。
- **EMA 驚奇**（`broker/memory/strategies/ema.py`）：純量 EMA 驚奇。**已整合**至 P1 SurprisePlugin。
- **符號驚奇**（`broker/memory/strategies/symbolic.py`）：頻率式狀態簽章驚奇。**已整合**至 P1 SurprisePlugin。
- **多維度驚奇**（`broker/memory/strategies/multidimensional.py`）：多維 PE 向量

---

## 6. 設定與參考文獻

```yaml
# agent_types.yaml 的 global_config，python -m broker.run 會讀取
global_config:
  memory:
    engine_type: humancentric
    ranking_mode: weighted    # 或 legacy：window_size + top_k_significant
    W_recency: 0.3
    W_importance: 0.5
    W_context: 0.2
    W_relevance: 0.0          # 情境共鳴（設 > 0 啟用）
    W_interference: 0.0       # 干擾式遺忘（設 > 0 啟用）
    interference_cap: 0.8
    max_working: 0            # 0 = 不限制
    max_longterm: 0
```

所有設定、範圍和預設值：[參數表](../references/parameter_table.md)。驚奇 plugin 在程式碼裡傳入，例如
`surprise_strategy=DecisionConsistencySurprise(mode="unigram")`。

### 參考文獻

[1] Tversky & Kahneman (1973). *Availability Heuristic*（新鮮度偏誤基礎）
[2] Friston (2010). *The free-energy principle*（驚奇最小化基礎）
[3] Kahneman (2011). *Thinking, Fast and Slow*（雙系統理論）
[4] Park et al. (2023). *Generative Agents*（新鮮度 x 重要性 x 相關性）
[5] Anderson & Neely (1996). *Retroactive Interference*（干擾式遺忘基礎）
[6] Itti & Baldi (2009). *Bayesian Surprise*（DCS plugin 基礎）
[7] Sun et al. (2016). *KISS for ABM*（機制複雜度論證）
[8] Tulving (1972). *Episodic vs Semantic Memory*（編碼特異性原則）
