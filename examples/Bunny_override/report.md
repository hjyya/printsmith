# 打印方案 · Stanford_Bunny.3mf

- 输出文件：`F:\orcaslicer-mcp\printsmith\examples\Bunny_override\Bunny_fine.3mf`（已内嵌完整打印配置，用 Snapmaker Orca 打开即可切片打印）
- 材料：**PLA**　策略：**balanced**
- 基线配置：Snapmaker U1 (0.4 nozzle) + 0.20mm Standard @Snapmaker U1 (0.4 nozzle) + Generic PLA @U1 0.4 nozzle（解析内置预设）
- 试切片验证：**通过**　预计耗材 **110.78 g**　预计时间 **6h 32m 15s**
- 参数落地校验：38 项全部生效，切片器没有静默忽略任何设置

## 一、模型体检

| 对象 | 尺寸 (mm) | 体积 (cm³) | 贴床面积 (mm²) | 悬空朝下面积 (mm²) | 倾倒角 | 最薄处 (mm) |
| --- | --- | --- | --- | --- | --- | --- |
| Orca Stanford Bunny | 120.0 × 92.1 × 118.4 | 353.8 | 3615 | 2194 | 42° | 28.7 |

判读方式：**悬空朝下面积**统计的是“朝下、而且正下方确实没有材料”的表面积，已经扣掉被自身结构托住的部分，所以它比单纯按 45° 法向统计更接近真实支撑需求；**倾倒角**是绕底面最不利边把件推倒所需的倾角，越小越容易被喷嘴带倒。

## 二、结论：要不要加支撑、怎么加

- **要加**，用树状（有机）支撑。全盘需要托住的悬空面积约 2194 mm²。
- 判定角度 45°，超过这个角度的斜面靠自身桥接就能成型，不再浪费支撑料。
- 顶面留 **0.2 mm** 间隙 + 2 层直线接口：既能托住平面，又能用手掰断、几乎不留毛刺。
- 支撑主体间距 3.0 mm：稀疏到足以省料和好拆，又不至于塌。

## 三、怎么稳、怎么好拆

- **Orca Stanford Bunny**：姿态稳定，按常规 brim 即可
- brim 与模型之间留 0.1 mm 缝隙，既连得住又好撕，不用刀刻。

## 四、参数决策明细

### 支撑

| 参数 | 取值 | 理由 |
| --- | --- | --- |
| `enable_support` | 开 | 检测到 2194mm² 悬空朝下面积（共 2238mm² 朝下面），需要支撑才能成型 |
| `support_type` | tree(auto) | 悬垂分散、以局部岛状为主：树状支撑接触点少、用料少、好拆，且不占用模型周围的走道；单材料 PLA 场景尤其划算 |
| `support_threshold_angle` | 45 | PLA 的悬垂临界角按 45°：超过这个角度的面自身能桥接成型 |
| `support_top_z_distance` | 0.2 | 支撑顶面与模型留 0.20mm 间隙：PLA 下这个距离既能托住平面，又能用手掰断 |
| `support_bottom_z_distance` | 0.2 | 底部同样留 0.2mm，热床侧不粘死 |
| `support_object_xy_distance` | 0.5 | 支撑与模型侧壁留 0.50mm，避免粘壁影响外观 |
| `support_base_pattern_spacing` | 3.0 | 支撑主体间距 3.0mm（越疏越省料、越好拆，但托举力下降） |
| `support_interface_top_layers` | 2 | 顶面 2 层致密接口：既保证悬垂底面质量，又不会和模型熔成一体 |
| `support_interface_pattern` | rectilinear | 接口层用直线：与模型底面的走线方向错开，最容易分离 |
| `support_remove_small_overhang` | 开 | 自动忽略细碎悬垂，减少难清理的小支撑柱 |
| `tree_support_branch_angle` | 40 | 树枝与竖直方向夹角 40°：足够自适应又不至于横生 |
| `tree_support_branch_diameter` | 2.0 | 树枝主干 2.0mm：U1 高速移动下不会晃倒 |
| `tree_support_tip_diameter` | 0.8 | 接触尖端 0.8mm，拆下来只留小凸点 |
| `tree_support_wall_count` | 1 | 支撑本身只走 1 圈墙：内部填充即可承力，省料 |
| `tree_support_auto_brim` | 开 | 树状支撑自动加小底座，防止高支撑被喷嘴带倒 |

### 附着与稳定

| 参数 | 取值 | 理由 |
| --- | --- | --- |
| `brim_type` | auto_brim | 交给 Orca 按每个对象的外形自动决定 brim 走向，避免手工画错的边角 |
| `brim_width` | 5 | PLA 的经验起步宽度 5mm |
| `brim_object_gap` | 0.1 | brim 与模型留 0.10mm 缝隙：贴得越紧越难撕，这个距离既连得住又好剥 |
| `elefant_foot_compensation` | 0.15 | 首层补偿：抵消热床边缘外扩，保证贴床面尺寸准确 |

### 强度

| 参数 | 取值 | 理由 |
| --- | --- | --- |
| `top_shell_layers` | 7 | 7 层顶壳 ≈ 0.84mm，避免顶面透出填充纹 |
| `bottom_shell_layers` | 5 | 5 层底壳 ≈ 0.60mm，兼顾底面质量与用料 |
| `ensure_vertical_shell_thickness` | ensure_moderate | 保证竖直薄壁处有连续外壳，避免出现只有填充的薄弱截面 |
| `sparse_infill_density` | 10% | 大体积件（354cm³）：降到 10% grid，省料优先 |
| `sparse_infill_pattern` | grid | 填充图案跟随上面的策略（grid=最快直线，gyroid=各向同性） |
| `internal_solid_infill_pattern` | monotonicline | 内部实心层同向走线，减少过挤出与刮擦 |
| `only_one_wall_top` | 关 | 顶面保留完整外壳，防止顶面塌陷出坑 |
| `wall_loops` | 4 | 你/Agent 明确指定，优先级高于自动决策 |

### 顶/底面

| 参数 | 取值 | 理由 |
| --- | --- | --- |
| `top_surface_pattern` | monotonic | 顶面单向走线，消除来回走线留下的接缝 |

### 速度与冷却

| 参数 | 取值 | 理由 |
| --- | --- | --- |
| `overhang_2_4_speed` | 50.0 | 悬垂程度 25~50% 的墙段降到 50mm/s：先冷却再走下一层，减少下垂（0 表示沿用原墙速） |
| `overhang_1_4_speed` | 0 | 0~25% 轻微悬垂不降速（0 = 沿用原墙速）：这一段几乎不影响成型，降速只会拖时间 |
| `bridge_speed` | 45.0 | 桥接走线 45mm/s：太快断丝、太慢下垂 |
| `slow_down_for_layer_cooling` | 开 | 小面积层自动延长冷却，PLA 悬垂/尖角才不会糊 |
| `slow_down_layer_time` | 8 | 层时间不足 8s 就降速，给冷却风扇留时间 |
| `initial_layer_speed` | 50.0 | 首层 50mm/s 左右，兼顾附着与效率 |
| `initial_layer_acceleration` | 500 | 首层低加速度，减少首层被拖动的风险 |
| `outer_wall_speed` | 80.0 | 你/Agent 明确指定，优先级高于自动决策 |

### 层高与细节

| 参数 | 取值 | 理由 |
| --- | --- | --- |
| `layer_height` | 0.12 | 你/Agent 明确指定，优先级高于自动决策 |

### 多色与效率

| 参数 | 取值 | 理由 |
| --- | --- | --- |
| `enable_prime_tower` | 关 | U1 四个独立挤出机、单材料打印不存在换料清洗：关掉擦料塔，直接省下几克料和几十秒 |

## 五、需要你留意的

- 整盘：1 个对象，总体积 353.8cm³，最大高度 118mm

## 六、落地验证

已用本机的 Snapmaker Orca 无头切片验证（`--slice 0`），结果显示：

- 切片成功，共 985 层
- 预计耗材 110.78 g / 89.34 cm³
- 预计时间 6h 32m 15s
- 写入的每一项参数都在 G-code 的配置块中原值回显，说明没有键名/取值被静默忽略
