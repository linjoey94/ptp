# Starlink 高重疊流量實驗

目前啟用 `traffic_matrix_mode = "apac_americas_high_overlap"`、`num_flows = 10`。
地面站固定為 `fixed_ground_stations.csv` 的 20 個城市：亞洲 10 個、美洲 10 個。
固定的是城市與位置；10 條 flow 的配對仍依 ISL 重疊程度選擇。

- 5 條亞太→美洲，5 條美洲→亞太；不是雙向成對的 20-flow 模式。
- 固定 20 個端點城市，每次選流都使用全部 20 點；10 組國家配對忽略方向後也不重複。
- 使用約 1 秒取樣的貪婪多起點搜尋，提高同方向 flow 共用有向 ISL 的程度；不保證全域最佳解。
- 選出後逐一驗證每個路由更新時刻的完整路徑，輸出重疊比例。
- Starlink-550：1584 顆衛星、plus-grid ISL。
- HARP CUBIC V6、300 秒、100 ms 路由更新、每條 flow 1 TB、從時間零開始。
- ISL/GSL 200/400 Mbps、Queue 各 250 packets。
- HARP 封包標記開啟，mark／echo 各 250 ms；TCP 演算法仍為 HARP CUBIC V6。
- Queue 取樣開啟，每 10 ms；逐次 Queue 變化與鏈路丟包紀錄皆開啟。
- ISL 利用率追蹤開啟，每 1 秒；人工排程丟包明確關閉。
- 上述選項由 `run_list.py` 設定，再由 Step 2 寫入新的 `config_ns3.properties`。

## 一次執行完整流程

在專案根目錄執行：

```bash
bash integration_cubic_kuiper_ptp2/run_integration_cubic.sh
```

依序執行：

1. `ensure_high_overlap_selection.py`：缺少候選路由時先呼叫 Step 1 `--candidates`，生成固定 20 城市的完整路由。
2. `select_high_overlap_flows.py`：選出 10 條 flow，報告名稱含星座與固定城市清單雜湊（`high_overlap_10flows_*_fixed20_*.json`）。
3. Step 1：確認正式拓撲完整；因正式網路與候選網路都是相同 20 點，直接沿用完整路由。
4. Step 2–5：建立 HARP CUBIC V6 run、模擬、分析、驗證。

候選與正式模擬都固定使用這 20 個城市，node ID 1584–1603，兩者共用同一份完整路由。
固定清單保留原始 local ID，座標來自原始城市目錄；城市名稱與國家代碼都會核對。
新舊節點 ID 對照位於網路目錄的 `ground_station_mapping.csv`。
第一次完整路由產生可能耗時；不會因為只存在少量路由檔就視為完整。

## 只準備選流與正式路由

從 `test_manila_dalian_over_kuiper` 執行：

```bash
../../env/bin/python ensure_high_overlap_selection.py
../../env/bin/python step_1_generate_satellite_networks_state.py
../../env/bin/python run_list.py
```

既有相同時長／間隔的完整路由會沿用。更新間隔或時長改變時，產生器會先核對
共用的衛星、鏈路、地面站及介面資料，符合才新增對應的 `dynamic_state_*` 子目錄。
例如同一網路目錄可同時保留 `dynamic_state_100ms_for_300s` 與
`dynamic_state_50ms_for_300s`；舊路由及共用靜態資料不會重寫。
若目標子目錄已存在但不完整，或靜態拓撲與目前設定不同，會停止並保留資料供檢查。
完成狀態分別寫在各路由子目錄；舊的網路根目錄完成標記保留相容。
既有選流報告會核對星座、時長、更新間隔與候選路由雜湊，符合才沿用。
若路由已改變，先封存舊報告再重新選流；新 run 會保存選流報告快照。
舊 Kuiper／原 20-flow 結果均保留。這個目錄使用 HARP CUBIC V6，啟用 HARP 封包標記；人工排程丟包關閉。

## 固定城市

亞洲：胡志明市、昆明、蘇州、雅加達、吉大港、大阪／近畿都會區、武漢、加爾各答、北京、班加羅爾。

美洲：聖保羅、瓜達拉哈拉、麥德林、蒙特婁、墨西哥城、紐約／紐瓦克、達拉斯／沃斯堡、蒙特雷、華盛頓特區、貝洛奧里藏特。

改固定點時請編輯 `fixed_ground_stations.csv`，保持 20 個不同城市且兩區各 10 個。
清單改變會使用不同拓撲／報告名稱，避免混用舊路由；每個新 run 都保存清單快照。

## V6 決策紀錄

Step 3 的 runner 會對每個新執行的子行程設定：

```text
NS_LOG=TcpHarpCubicV6=level_info|prefix_time
```

V6 的 `HarpV6Decision` 與 `HarpV6Signal` 會隨模擬 stdout/stderr 一起保存到
該 run 的 `logs_ns3/console.txt`；執行 manifest 的 `environment.NS_LOG` 保存實際設定。
決策紀錄包括分類、訊號／gap 條件、beta、CWND／目標視窗等欄位，依分支而異。
此設定只套用到模擬子行程，不更改父行程環境，也不回填舊模擬紀錄。
舊 run 無法補回當時未記錄的決策；請由 Step 2 建立新版本再執行 Step 3。

查看新紀錄：

```bash
rg 'HarpV6Decision|HarpV6Signal' temp/runs/<新run名稱>/logs_ns3/console.txt
```
