# 網路事件紀錄

下次重新模擬才會產生新事件，既有 300 秒資料不會被補寫或覆蓋。

在 run 的 `config_ns3.properties` 設定：

```properties
enable_link_drop_logging=true
enable_link_queue_event_logging=false
tcp_flow_enable_logging_for_tcp_flow_ids=set(5)
```

此實驗的 template 已啟用鏈路丟包紀錄；TCP 事件沿用既有 flow logging ID 選擇。
若要記錄所有 device TxQueue 的精確 queue 長度變化，將
`enable_link_queue_event_logging=true`。事件量可能很大，預設關閉。

輸出皆位於該 run 的 `logs_ns3/`：

- `link_drops.csv`：IPv4 封包在 device TxQueue、root queue disc 或 Traffic Control `TcDrop` 的丟包；包含奈秒時間、來源節點、固定下一跳節點（若有）、device、層級、原因、兩層 queue 長度、packet UID、IP/port、TCP seq/ack/flags、payload bytes。Queue disc 的前後丟包分別掛接，不重複記錄總 Drop trace。
- `link_interfaces.csv`：node/device/type/IP 與固定 peer 對照。共享 GSL channel 的 `peer_node=-1`，需以封包 IP、路由狀態判斷下一跳；不要把 -1 當作衛星。Traffic Control 的 `TcDrop` 只提供節點與封包，沒有輸出 device；此層的 device、peer 與 queue 長度一律記為 -1，需對照當時路由與 queue event，而不再次呼叫路由決策。
- `link_queue_events.csv`（可選）：device queue 每次長度變動，含初始 0 時刻樣本。這不是 queue disc 的逐事件長度紀錄。
- `tcp_flow_N_events.csv`：`data_rto` 是資料重傳計時器實際到期，記錄退避和縮窗前的 RTO、head sequence、CWND、bytes in flight；`retransmission` 是實際重送封包，含 seq/payload。IP/port 可與丟包紀錄關聯。無意義欄位使用 -1；`data_rto` 的 payload_bytes=0。IPv6 endpoint 欄位留空，鏈路丟包目前限 IPv4。

`data_rto` 不包含 SYN/FIN 控制封包 timeout。既有 ns-3 `RTO` trace 是計時器長度變動，不能當作 timeout 次數。
同一 flow、IP/port、序號的丟包與後續重傳可用來定位；ACK 丟失、重排序與其他丟包點仍可能共同影響結果，不宜只按接近時間歸因。
這些紀錄涵蓋 device queue、root queue disc 及 Traffic Control 停止佇列的丟棄，不包含所有 routing/PHY/link-down 丟棄。

ns-3 的解壓源碼不受版本控制；新增 trace 保存在
`ns3-sat-sim/patches/data-rto-trace.patch`。`build.sh` 和 `rebuild.sh`
會自動套用，也可以手動執行：

```bash
bash ns3-sat-sim/apply-network-logging-patch.sh
cd ns3-sat-sim/simulator
./ns3 build main_satnet
```

修改 TCP socket trace 後需重編譯受影響的模組；不要混用舊的函式庫與新標頭。


## flow 5 前 6 秒的定位結果

同 seed、20 flows 的獨立重跑，已對照 TCP 序號、逐跳收發、TcDrop 與 device queue 長度：

| data RTO 時間（秒） | head seq | 原封包丟棄時間 | 首次重傳丟棄時間 | 丟棄位置 |
|---|---|---|---|---|
| 1.462553714 | 332581 | 0.292805474 | 0.462703794 | 地面站 1249 的 GSL 輸出（往 616） |
| 4.739080672 | 2791741 | 3.581317018 | 3.822652268 | 衛星 616 的 device 2（往 615） |

四個丟棄時刻，對應 device queue 都是 100 packets（配置上限），
Traffic Control 因 device queue stopped 且未安裝 queue disc 而丟棄新封包。
因此不會觸發 device queue 的 Drop，也不是 root queue disc 的 Drop。
先前 logger 未掛接 TcDrop，不能將舊版空白 link_drops.csv 解讀為沒有排隊壅塞丟包。

在 3.5 秒的路由狀態，616→615 同時承載 flow 5、18 的資料與 flow 4、19 的 ACK。
flow 5 在 66.9 秒換手到 615 後，避開 616→615；67–75 秒平均 goodput 為 8.25378 Mbps，
10–50 秒為 2.721912 Mbps。前 6 秒已定位的丟包不足以逐筆解釋完整前 50 秒的所有縮窗。


## 保留舊資料的重跑方式

`step_2`、`step_3`、`step_4` 已加入既有輸出檢查，遇到同名舊 run、logs 或分析結果會停止，不再自動刪除或覆寫。

使用 `python3 rerun_with_logging.py` 會複製設定與 schedule 到原名稱加 `_1`、`_2`、`_3` 的新 run，
已存在的編號自動跳過；原 run、data、pdf 保留。預設沿用原模擬時長。
`--duration-s 90` 可只跑前 90 秒，`--queue-events` 額外記錄逐介面 queue 變化，
`--prepare-only` 只建立新設定，不開始模擬。新 run 的 console 與事件寫入新目錄的 `logs_ns3/`。


## HARP V6 決策紀錄

新 run 由 `run_execution.py` 啟用 `TcpHarpCubicV6=level_info|prefix_time`。
`HarpV6Decision`／`HarpV6Signal` 與其他 console 輸出一起寫入 `logs_ns3/console.txt`，
實際 `NS_LOG` 設定記錄於 `execution_manifest.json` 的 `environment`。
分析時可依模擬時間，對照 TCP 重傳／RTO、相同序號丟包及 Queue；若同一時間涉及多個
flow，應保留歸屬不明的情況，不猜測 flow ID。既有結果不會被覆寫或補填。
