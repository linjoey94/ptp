# 亞太／美洲高重疊流量

目前為 10 條非雙向配對 flow：亞太→美洲 5 條、美洲→亞太 5 條。
地面站固定使用 `fixed_ground_stations.csv` 內的 20 個城市（亞洲／美洲各 10 點）。
`select_high_overlap_flows.py` 只在這 20 點之間挑選高重疊配對，端點城市與忽略方向的國家配對均不重複。

`ensure_high_overlap_selection.py` 準備固定 20 點的路由與核對／產生選流報告；
`run_list.py` 讀入報告後，正式模擬使用相同 20 點及相同路由。
Starlink node ID 為 1584–1603；原始城市 ID 對照保存在 `ground_station_mapping.csv`。

原本 20-flow 亞洲↔美洲雙向配對仍可選用：將 `traffic_matrix_mode` 改回
`"asia_americas_reciprocal"`，並把 `num_flows` 改回 `20`。

操作與參數請見 [ENVIRONMENT.md](ENVIRONMENT.md)。
