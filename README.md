# Blender iPhone Safari 实时取景运镜控制器 (`blender-cam-controller`)

零付费、零第三方依赖、无需在手机安装任何 App —— 直接通过局域网 **iPhone Safari** 浏览器，把手机变成 **Blender 5.x** 的无线体感虚拟摄影机与实时取景监视器。

仓库中同时附带一套完整的 **日式厨房与餐厅白模演示场景**（含建筑结构、阳台、橱柜餐桌椅、红酒杯、蛋糕、易拉罐及粉/蓝双人白模）。

---

## 核心特性

- **100% 免费且零 App 安装**：直接用 iPhone 自带 Safari 打开本地 HTTPS 页面即可，不依赖任何收费 iOS 应用或第三方 Python 库。
- **实时取景器画面回传**：利用 Blender `gpu.types.GPUOffScreen` 离屏抓取 3D 视口相机画面，后台 `numpy + zlib` 极速编码推流到手机背景（支持 `384p` / `512p` / `640p` 切换与 `ETag/304` 增量缓存），手机屏幕直接变成无线监看器。
- **iPhone 陀螺仪体感摇镜**：遵循 W3C 右手 Z-up 四元数对齐算法，与 Blender 坐标系一致，支持「视角回中」以任意舒适握持角度设为零点。
- **多指触控 HUD 操控**：
  - **左摇杆**：相机前后推拉（Dolly）与左右平移（Truck）
  - **右摇杆**：触控摇镜与俯仰（可与陀螺仪叠加微调）
  - **左侧竖向滑杆**：升降高度（松手自动回中归零）
  - **右侧竖向滑杆**：实时镜头焦距缩放（`14mm ~ 85mm`）
- **无闪烁关键帧录制**：一键录制相机位置、旋转与焦距到时间轴；播放与拖动时间轴时自动让权，重录时自动清理后续旧帧，避免回放闪烁。
- **Blender 侧边栏控制（`N` → `iPhone 运镜`）**：支持相机切换、移动速度/灵敏度/阻尼调节、三轴独立方向反转开关、画质/帧率设置及一键清空相机关键帧。

---

## 目录结构

```text
blender-cam-controller/
├── .gitignore
├── LICENSE
├── README.md
├── iphone_vcam_controller.py      # Blender 5.x 插件 / 启动脚本（含本地 HTTPS 与手机网页端）
├── start_iphone_remote.command    # macOS 一键启动示例场景并开启遥控服务
├── scene/
│   ├── japanese_kitchen_whitebox.blend  # 日式厨房白模演示场景（含粉/蓝人物与三组机位）
│   └── build_kitchen_scene.py           # 场景白模程序化生成脚本
└── docs/
    └── images/                    # 手机操作界面截图与示例场景渲染预览图
```

---

## 操作界面展示

在 iPhone Safari 打开本地 HTTPS 地址后，Blender 3D 视口画面会实时回传为全屏取景背景，叠加半透明 HUD 控制组件：

| 横屏电影取景模式（推荐握持） | 竖屏模式 |
| :---: | :---: |
| <img src="docs/images/ui_mobile_landscape.png" alt="iPhone Safari 横屏实时取景与操控界面" width="560" /> | <img src="docs/images/ui_mobile_portrait.png" alt="iPhone Safari 竖屏界面" width="200" /> |

- **顶部状态栏与快捷键**：显示延迟与实时推流帧率（如 `1ms · 12fps`）、画质切换（`384p` / `512p` / `640p`）、机位切换，以及 **实时画面 / 启用陀螺仪 / 视角回中 / 录制 / 重置机位** 按钮。
- **双侧竖向滑杆**：左侧控制相机 **升降高度**（松手自动回中归零），右侧实时调节 **镜头焦距**（`14mm ~ 85mm`）。
- **双触控摇杆**：左摇杆控制 **前后推拉与左右平移**，右摇杆支持 **摇镜与俯仰微调**（可与陀螺仪叠加）。

---

## 演示模型预览

| 室内主视角 (`Camera_Main`) | 餐桌与人物特写 (`Camera_Closeup_Dining`) | 外部阳台 (`Camera_Balcony`) |
| :---: | :---: | :---: |
| ![主视角](docs/images/preview_camera.png) | ![餐桌特写](docs/images/preview_dining_closeup.png) | ![外部阳台](docs/images/preview_balcony.png) |

---

## 快速上手（macOS + Blender 5.x）

### 方式一：一键启动示例场景
1. 确保 Mac 与 iPhone 连接在**同一局域网 Wi-Fi**，且电脑已安装 Blender 5.x。
2. 在终端执行或直接双击 [`start_iphone_remote.command`](start_iphone_remote.command)（如提示权限不足先执行 `chmod +x start_iphone_remote.command`）。
3. Blender 启动后会打开演示场景并打印局域网访问地址（例如 `https://192.168.1.x:8443`）；按小键盘 `0` 或点击视口右上角相机图标进入镜头视角。
4. 在 iPhone **Safari** 中打开终端提示的 `https://<Mac局域网IP>:8443`：
   - 首次访问自签名 HTTPS 会提示「此连接非私人连接」，点击 **「显示详细信息」→「访问此网站」** 即可（iOS 规定必须在 HTTPS 下才允许网页读取陀螺仪）。
5. 点击页面上的 **「启用陀螺仪」** 并允许权限，即可边看实时画面边用手机体感与摇杆运镜。

### 方式二：作为插件安装到任意 Blender 工程
1. 打开 Blender → `编辑 (Edit) > 偏好设置 (Preferences) > 插件 (Add-ons) > 从磁盘安装...`，选择 [`iphone_vcam_controller.py`](iphone_vcam_controller.py) 并勾选启用。
2. 在 3D 视口按 **`N`** 展开右侧边栏，切到 **`iPhone 运镜`** 标签页，点击 **「启动 iPhone 遥控服务」** 即可控制你自己的任意场景摄像机。

---

## Blender 侧边栏说明（`N` → `iPhone 运镜`）

- **控制相机**：默认跟随场景当前激活相机，也可固定指定某台摄像机。
- **实时画面与画质**：可开关手机推流、切换 `384p` / `512p` / `640p` 分辨率及调整帧率上限（5–25 FPS）。
- **手感与反转**：可调节移动速度、摇杆灵敏度、陀螺仪倍率、平滑阻尼，以及 `反转左摇杆平移`、`反转右摇杆摇镜`、`反转陀螺仪方向`。
- **录制与清理**：支持手机端或电脑端开始/停止录制关键帧，以及一键 **「清空相机关键帧」**。

---

## 环境要求

- **电脑端**：macOS + Blender 5.0+（已在 Blender 5.3.0 测试通过，依赖系统自带 `openssl` 生成本地自签名证书）。
- **手机端**：iPhone（iOS Safari 浏览器），与电脑处于同一局域网 Wi-Fi。
