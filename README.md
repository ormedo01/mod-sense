<div align="center">

<img src="assets/mod-sense.png" alt="Mod Sense Logo" width="128" />

# Mod Sense v1.0.0

**Suíte nativa Linux (GTK4 + Libadwaita + Cairo) para telemetria gamer em tempo real, controle seguro de energia e fans, inicializador Steam/Heroic/Lutris, gerenciador de mods com backup automático, manutenção do sistema e assistente de otimização por IA.**

![Platform](https://img.shields.io/badge/Platform-Linux%20Desktop-2ec27e?style=flat-square)
![UI](https://img.shields.io/badge/UI-GTK4%20%2B%20Libadwaita%20%2B%20Cairo-3584e4?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.10%2B-9141ac?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-e5a50a?style=flat-square)

</div>

---

## Sumário

1. [Visão Geral](#visão-geral)
2. [Telas e Funcionalidades](#telas-e-funcionalidades)
   - [Monitoramento em Tempo Real](#1-monitoramento-em-tempo-real-monitor)
   - [Modos de Energia, Dynamic Boost & Curva Segura de Fans](#2-energia-fans-dynamic-boost--saúde-da-bateria-energia--fans)
   - [Biblioteca Unificada, Wrapper Steam & Snapshots de Saves](#3-biblioteca-unificada-wrapper-steam--snapshots-de-saves-jogos)
   - [Gerenciador de Mods & Editor Rápido](#4-gerenciador-de-mods--editor-rápido-mods)
   - [Gerenciador de Processos, Limpeza Gamer & Saúde Linux](#5-processos-ao-vivo-limpeza-gamer--proton-ge-processos)
   - [Assistente IA Otimizador](#6-ia-otimizador-opencode-cli--openrouter--apis-ia-otimizador)
   - [Widgets de Área de Trabalho & Benchmark OSD](#7-widgets-de-área-de-trabalho--benchmark-osd-kde-plasma-6-gnome-cosmic--rtss)
3. [Como Funciona Internamente (Arquitetura)](#como-funciona-internamente-arquitetura)
4. [Instalação Multi-Distro](#instalação-multi-distro)
5. [Gerar Pacotes Nativos (.pkg.tar.zst, .deb, .rpm)](#gerar-pacotes-nativos-da-distro)
6. [Controle Sem Senha (Sudoers + Udev)](#controle-sem-senha-sudoers--udev)
7. [Estrutura do Repositório e Armazenamento Local](#estrutura-do-repositório-e-armazenamento-local)
8. [Solução de Problemas (FAQ)](#solução-de-problemas-faq)
9. [Privacidade, Segurança e Termo de Uso](#privacidade-segurança-e-termo-de-uso)
10. [Licença](#licença)

---

## Visão Geral

O **Mod Sense** foi projetado para resolver na raiz os principais gargalos de quem joga no Linux (especialmente em notebooks híbridos e desktops modernos) sem exigir comandos manuais ou perder qualidade visual nos jogos:

- **Tema Claro e Escuro com Efeito Glassmorphism**: alternância instantânea no cabeçalho com persistência de preferência.
- **Verificação Inicial Guiada (Sistema, Desktop & IA)**: ao iniciar, valida automaticamente se há IA configurada (OpenCode/OpenRouter/API local), suporte de controle de Watts da CPU (`ryzenadj` em AMD Ryzen Mobile ou Intel RAPL nativo), permissões sem senha, `nvidia-powerd`, requisitos de **Overlay Fullscreen & Widgets para KDE Plasma, COSMIC e GNOME** (`gtk4-layer-shell`, `mangohud`, Plasmoid/Extensão GNOME), `gamemode` e `lm_sensors`, exibindo banner/modal com instalação rápida e botão **"Validar com a IA"**.
- **Zero Downgrade Visual**: todos os pacotes e ajustes integrados de otimização (DXVK, async streaming, UE4SS/nostutter) preservam 100% da resolução, texturas, nitidez e sombras do jogo.
- **Segurança Térmica Obrigatória**: as curvas de ventoinha possuem travas mínimas de velocidade e **Fail-Safe automático (`0,0` Auto EC)** caso CPU ou GPU atinjam o teto térmico.
- **Suporte Adaptativo de Hardware**:
  - **Notebooks híbridos (ex.: NVIDIA RTX + AMD Radeon / Intel iGPU)**: exibe `Processador → RAM → Placa de Vídeo Dedicada (com VRAM integrada) → Placa de Vídeo Integrada`.
  - **Notebooks/PCs apenas com vídeo integrado**: adapta automaticamente para `Processador → RAM → Placa de Vídeo Integrada → VRAM Compartilhada`.
  - **Desktops apenas com GPU dedicada**: adapta para `Processador → RAM → Placa de Vídeo Dedicada → Memória VRAM`.

---

## Telas e Funcionalidades

### 1. Monitoramento em Tempo Real (`Monitor`)

![Monitoramento em Tempo Real — Painel Principal](assets/prints/tela%20inicial%201.png)

- **Gráficos Circulares em Tempo Real (Cairo, 1 Hz)**:
  - **Processador (CPU)**: uso %, temperatura (`k10temp` / `zenpower` / `coretemp`), consumo em Watts (RAPL/PPT) e clock médio.
  - **Memória RAM**: uso %, em uso, total e disponível em GB.
  - **Placa de Vídeo Dedicada** *(ou GPU principal)*: uso %, temperatura, clock core, consumo/limite TGP e uso de **VRAM**.
  - **Placa de Vídeo Integrada** *(em sistemas híbridos)*: leitura direta via `/sys/class/drm/card*/device` (`gpu_busy_percent`, `freq1_input`, temperatura `hwmon` e memória UMA/GTT).
- **Cabeçalho Inteligente**:
  - Pílula de **Saúde Térmica** (`Térmico: Normal`, `Power Cap GPU` ou `GPU Thermal Throttle` lidos diretamente dos flags de clock da GPU e temperatura da CPU).
  - Seletor rápido com check (`✓ Modo: Balanceado ▾`) sincronizado com a aba **Energia & Fans** e com o **menu da bandeja**.
  - Leitores contínuos de RPM das ventoinhas e alvo ativo da curva.
  - **Banner de Verificação Inicial (`Diagnóstico Inicial`)**: alerta discreto na parte superior sempre que faltar configuração de IA, `ryzenadj` (AMD) ou permissões recomendadas, com acesso em 1 clique à modal detalhada.
- **Faixa Central Unificada**:
  - **Refrigeração**: gráficos circulares independentes para cada ventoinha (`Fan CPU` / `Fan GPU`) + alvo atual.
  - **SSD & Rede**: barras horizontais de ocupação das partições (`/` e bibliotecas de jogos), tráfego de rede em `KB/s` e taxa de leitura/escrita de disco (`MB/s`).
  - **Jogo em Execução**: detecção automática de árvore de processos do jogo ativo com barras horizontais de CPU, RAM, VRAM por PID (`nvidia-smi pmon`), uso GPU%, nome do executável, PID, tempo de sessão e alerta automático **`⚠ Usando iGPU`** em notebooks híbridos caso o jogo não esteja usando a GPU dedicada.
- **Histórico de 60 Segundos**: gráfico linear com **GPU %**, **VRAM %**, **GPU °C** e **CPU °C**.

![Monitoramento — Stutter Profiler, Comparador de Sessões e Hardware](assets/prints/tela%20inicial%202.png)

- **Stutter Profiler Integrado (IA) & Comparador de Sessões (Antes × Depois)**:
  - Registra automaticamente picos e quedas de GPU/TGP durante o gameplay, salva relatórios por sessão e permite comparar duas partidas lado a lado ou enviar o log para diagnóstico no assistente de IA *(habilitado quando há uma LLM configurada)*.
- **Informações do Hardware & Sistema**: resumo completo de CPU, dGPU, VRAM/TGP, iGPU, RAM, distro/kernel e controladores ativos.

---

### 2. Energia, Fans, Dynamic Boost & Saúde da Bateria (`Energia & Fans`)

![Modos de Energia, Dynamic Boost e Curva Segura de Fans](assets/prints/energia%20e%20fans%201.png)

- **Modos de Energia do Sistema (`Econômico`, `Balanceado`, `Performance`)**:
  - Card ativo destacado com borda iluminada e selo **`✓ Ativo`**.
  - Integra `powerprofilesctl`, `/sys/firmware/acpi/platform_profile` (`low-power` / `quiet` / `balanced` / `balanced-performance` / `performance`) e reinicialização inteligente do `nvidia-powerd` apenas quando o perfil realmente muda (evitando erros de `start-limit-hit`).
- **Painel Dynamic Boost (`nvidia-powerd`)**:
  - Exibe em tempo real se o Dynamic Boost 2.0 está ativo e o TGP liberado (ex.: 60 W base → até 75 W máx), com botão **`Reativar Dynamic Boost`** / **`Reiniciar`** em 1 clique.
- **Limite de Potência (Watts) & Clock da CPU (3 Backends Automáticos)**:
  - Detecta automaticamente a classe da CPU (`U/P`, `H/HS`, `HX`, `Desktop`) para definir faixas seguras em Watts e oferece presets rápidos (**Silencioso**, **Gamer Equilibrado**, **Máximo**) por modo de energia.
  - Suporta **Intel RAPL** nativo (`PL1/PL2` via `/sys/class/powercap`), **AMD Ryzen Mobile** via `ryzenadj` (`STAPM/Fast/Slow` + teto térmico SMU com reaplicação periódica) e controle universal nativo via kernel (`Teto de Clock MHz`, `Turbo Boost` e `EPP`).

![Limite de Potência (Watts) e Clock da CPU](assets/prints/limite-potencia-cpu.png)
- **Curva Segura de Ventoinhas com Piso Travado & Histerese**:
  - Editor visual em Cairo com 4 faixas térmicas editáveis por modo:
    - `< 60 °C` (Ocioso): mínimo `0%` (Auto EC)
    - `60 °C – 69 °C` (Morno): piso mínimo obrigatório **`38%`**
    - `70 °C – 77 °C` (Carga): piso mínimo obrigatório **`46%`**
    - `78 °C – 91 °C` (Intenso): piso mínimo obrigatório **`52%`**
  - **Histerese & Modo do Sensor**: seletor entre **Média suavizada 6s** (evita aceleração por picos curtos de CPU), **Máximo instantâneo (CPU/GPU)** ou **Priorizar GPU (CPU >=84°C)**. A histerese aguarda 2 amostras consecutivas (~5 s) para subir degrau e exige queda de **3 °C** antes de reduzir a rotação.
  - **Fail-Safe Instantâneo**: acima do limite configurado (até `92 °C CPU / 86 °C GPU`), devolve imediatamente para **`0,0` (Auto EC)** sem atraso de histerese.

![Saúde da Bateria, Automação, Bandeja e Autostart](assets/prints/energia%20e%20fans%202.png)

![Mais Opções de Energia, Saúde da Bateria, Autostart e Botões de Widgets/OSD](assets/prints/mais-opcoes-energia.png)

- **Automação Inteligente, Gaming Focus & Backup**:
  - **Auto Game Mode**: aplica o modo de energia, TDP exclusivo do jogo e curva de fans configurados para o jogo aberto (mesmo iniciado diretamente pela Steam/Heroic/Lutris) e restaura **Balanceado** ao fechar.
  - **Gaming Focus (`systemd-inhibit`) & Prioridade de Processo**: impede suspensão/bloqueio de tela durante o gameplay e aplica prioridade `nice -4` + I/O Best-Effort ao processo principal do jogo.
  - **Exportar / Importar Perfil (`.json`)**: salva e restaura curvas de fans, limites TDP da CPU e perfis de jogos em um único arquivo (excluindo chaves de API).
  - **Iniciar sempre no modo Balanceado**: garante inicialização limpa e silenciosa ao abrir o aplicativo.
  - **Iniciar com o sistema (`Autostart`)**: cria/remove `~/.config/autostart/mod-sense.desktop --minimized`, sincronizado com o menu da bandeja.
  - **Tomada × Bateria**: alternância automática ao plugar/desplugar o carregador.
- **Saúde da Bateria (Acer `linuwu_sense`)**:
  - Limitador de carga em **80%** (`battery_limiter`) e configuração de **USB Charging** (`0% / 10% / 20% / 30%`).
- **Bandeja do Sistema (`StatusNotifierItem` / DBusMenu)**:
  - Ícone nativo na barra do KDE Plasma / GNOME / XFCE com tooltip térmico ao vivo e menu de contexto com **`✓`** no modo ativo e **`✓ Iniciar com o sistema`**.
- **Widgets para Área de Trabalho (KDE Plasma 6, GNOME, COSMIC/Wayland)**:
  - **Plasmoid KDE Plasma 6 (`dev.modsense.widget`)**: widget glassmorphism QML nativo para área de trabalho e painel com sparklines de Rede, barras segmentadas LED de CPU/RAM/GPU/VRAM, CPU Watts/TDP/Clock, TGP/Dynamic Boost, Fans RPM, alerta `⚠ Usando iGPU` e troca rápida de modo (**Eco / Balanceado / Performance**). Instalável em 1 clique na aba **Energia & Fans** ou automaticamente pelo `./install.sh`.
  - **Extensão GNOME Shell (`dev.modsense@modsense.dev`)**: indicador no painel superior com card completo e controles de modo/fans/widget.
  - **Widget Flutuante Nativo (`mod-sense --widget`) + CLI (`mod-sense-ctl`)**: janela GTK4/Cairo translúcida arrastável para **COSMIC**, **GNOME**, **KDE** e **Hyprland/Sway**, além de saída JSON (`mod-sense-ctl status` e `mod-sense-ctl waybar`).

---

### 3. Biblioteca Unificada, Wrapper Steam & Snapshots de Saves (`Jogos`)

![Biblioteca de Jogos, Configurações por Jogo, Steam Wrapper e Snapshots](assets/prints/jogos.png)

- **Escaneamento Multi-Launcher**: detecta automaticamente jogos **Steam** (`libraryfolders.vdf` + `appmanifest_*.acf`), **Heroic Games Launcher** (Epic/GOG/Amazon) e **Lutris**, incluindo capas, engine detectada (Unreal Engine, Unity, RE Engine, Godot, Source, etc.) e contador de mods ativos.
- **Perfis Individuais por Jogo**:
  - Modo de Energia ao jogar (`Econômico`, `Balanceado`, `Performance`) e **Limite TDP CPU exclusivo em Watts** (`0 = padrão do modo`).
  - Curva segura de fans, isolamento de placa de vídeo dedicada (`VK_ICD_FILENAMES`, `__NV_PRIME_RENDER_OFFLOAD`, `DXVK_FILTER_DEVICE_NAME`), `DXVK_STATE_CACHE=1`.
  - Flags modernas Proton/NVIDIA: **`PROTON_USE_NTSYNC=1`**, **`PROTON_ENABLE_NVAPI=1`** (DLSS/Reflex), cache estendido de Shaders NVIDIA (10 GB) e botão rápido **`ProtonDB`**.
  - Auto-injeção de `WINEDLLOVERRIDES="dwmapi=n,b"` quando `dwmapi.dll` (UE4SS) existe.
  - Toggle do **MangoHud (`MANGOHUD=1`)**, **Feral GameMode (`gamemoderun`)**, **Trava de FPS (`DXVK_FRAME_RATE`)** e argumentos extras.
- **Integração Steam em 1 Clique**:
  - Gera a linha `/home/.../mod-sense-launch <appid> %command%` e aplica direto no `localconfig.vdf` da Steam com backup automático.
- **Snapshots de Savegames & Configs**:
  - Localiza pastas de saves no prefixo Proton (`compatdata/<appid>/pfx/...`) e cria arquivos compactados `.tar.gz` com metadados em `~/.local/share/mod-sense/save_backups/`.
  - Restauração segura com criação automática de um snapshot `_pre_restore` antes de sobrescrever arquivos atuais.

---

### 4. Gerenciador de Mods & Editor Rápido (`Mods`)

![Gerenciador de Mods, Editor de Configs e Limpeza de Cache](assets/prints/mods.png)

- **Mods Integrados de Otimização (Backup Automático)**:
  - **HumanitZ PerfOpt Pack v1.2** (`UE4SS v4 + LevelPin + nostutter_vanilla + dxvk.conf`): mantém 100% do visual padrão eliminando congelamentos de streaming de subníveis.
  - **Mod Universal Anti-Stutter UE4 / UE5**: aplica CVars não-visuais seguros de streaming assíncrono, GC incremental e shader cache em qualquer jogo Unreal Engine.
- **Instalador Personalizado + Manifests**:
  - Instala `.zip`, arquivos avulsos ou pastas para a **Raiz do Jogo**, pasta **`Binaries/Win64`**, **`Content/Paks`** ou **`UE4SS Mods`**.
  - Rastreia todos os arquivos instalados em manifestos JSON, faz backup de arquivos originais substituídos e permite **Desinstalar e Restaurar Backup** sem deixar rastros.
- **Importar / Exportar Mod Pack (`.zip`)**: empacota ou restaura todos os mods de um jogo em segundos.
- **Editor Rápido de `dxvk.conf` / `Engine.ini`**: edite diretamente pela interface e clique em **`Salvar com Backup`**.
- **Armazenamento Proton & Shader Cache**: mostra tamanho ocupado por `compatdata` e `shadercache` do jogo com botão dedicado de limpeza.

---

### 5. Processos ao Vivo, Limpeza Gamer & Proton-GE (`Processos`)

![Gerenciador de Processos ao Vivo Ordenável](assets/prints/processos.png)

Dividida em 3 sub-abas acessíveis no canto superior direito:
1. **Processos ao Vivo**:
   - Tabela em tempo real com ordenação clicável por **Processo**, **PID**, **CPU %**, **GPU / VRAM** (`nvidia-smi pmon`) e **RAM**.
   - Busca instantânea, pausa da lista e botões **`Encerrar (SIGTERM)`** / **`Forçar (SIGKILL)`** com proteção contra encerramento acidental do próprio **Mod Sense** ou processos críticos do sistema (`systemd`, `kwin_wayland`, `plasmashell`, `dbus`, `pipewire`, etc.).
2. **Limpar Temporários (Sistema + Limpeza Gamer)**:
   - **Sistema**: `/tmp` do usuário, miniaturas (`~/.cache/thumbnails`), lixeira, caches gerais antigos e caches de pacotes (`pacman` / `apt` / `dnf`).
   - **Limpeza Gamer**: logs antigos da Steam/Proton, **Shader Caches de jogos desinstalados**, cache de shaders NVIDIA/Mesa, e detecção segura de **prefixos `compatdata` órfãos** (cruzando todos os `appmanifest_*.acf` instalados para nunca marcar jogos ativos ou runtimes do Proton).
3. **Proton-GE & Saúde Gamer**:
   - **Instalador Proton-GE em 1 Clique**: consulta a release mais recente no GitHub (`GloriousEggroll/proton-ge-custom`), baixa, verifica e extrai direto em `compatibilitytools.d`.
   - **Configurador Visual do MangoHud & Benchmark OSD (`--osd`)**: aplica presets prontos (**Benchmark RTSS / Afterburner**, **Compacto**, **Completo**, **Minimalista FPS**, **Sem Overlay**) em `~/.config/MangoHud/MangoHud.conf` com backup prévio `.pre-modsense.bak`, além de janela flutuante em tempo real **`mod-sense --osd`** com **tamanho de fonte** e **densidade do fundo Glass** configuráveis ao vivo (também sincronizados com o MangoHud in-game).
   - **Parâmetros de Kernel & Latência Gamer**: inspeciona `vm.max_map_count`, `kernel.split_lock_mitigate`, `Swap/ZRAM`, `CPU Scheduler/Governor` (`sched_ext`) e `Transparent HugePages`, com botão **`Aplicar Tuning Seguro (sysctl)`** em `/etc/sysctl.d/99-mod-sense-gaming.conf`.

---

### 6. IA Otimizador (`OpenCode CLI` + `OpenRouter` / APIs) (`IA Otimizador`)

![Assistente IA Otimizador integrado com OpenCode e OpenRouter](assets/prints/ia%20otimizador.png)

- **Dois motores híbridos configuráveis**:
  - **OpenCode CLI (agente local)**: executa análises diretamente na pasta do jogo selecionado ou abre uma sessão no terminal no diretório do jogo.
  - **OpenRouter API / APIs OpenAI-compatíveis** (Ollama, LM Studio, OpenAI): chave armazenada localmente em `~/.config/mod-sense/secrets.json` com permissão restrita `0600`.
- **Contexto Inteligente**: injeta no prompt o hardware detectado, versão de driver, modo de energia, engine e diretório do jogo selecionado, além de atalhos rápidos para **Diagnosticar travamentos**, **Gerar `Engine.ini` + `dxvk.conf`**, **Criar script Lua UE4SS** e **`Salvar Último Código no Jogo`**.

---

### 7. Widgets de Área de Trabalho & Benchmark OSD (`KDE Plasma 6`, `GNOME`, `COSMIC` & `RTSS`)

O **Mod Sense** estende a telemetria e os controles exclusivos do sistema para a área de trabalho e para cima dos jogos sem duplicar leituras do `nvidia-smi` (via ponte 1 Hz `widget_state.json` + CLI `mod-sense-ctl`):

| Widget Nativo KDE Plasma 6 (`dev.modsense.widget`) | Widget Flutuante GTK4/Cairo (`mod-sense --widget`) | Benchmark OSD em Tempo Real (`mod-sense --osd`) |
| :---: | :---: | :---: |
| ![Widget Nativo KDE Plasma 6](assets/prints/widget-kde.png) | ![Widget Flutuante GTK4/Cairo](assets/prints/widget-flutuante.png) | ![Benchmark OSD em Tempo Real com FPS](assets/prints/benchmark.png) |

- **Plasmoid Nativo KDE Plasma 6 (`dev.modsense.widget`)**:
  - Widget QML translúcido instalável automaticamente pelo `./install.sh` (ou em 1 clique na aba **Energia & Fans**) para fixar na **Área de Trabalho** ou no **Painel**.
  - Exibe sparklines de Rede, barras segmentadas LED de CPU/RAM/GPU/VRAM, Watts/TDP da CPU, TGP/Dynamic Boost da GPU, RPM das fans + botão alternador da curva, jogo em execução + alerta `⚠ Usando iGPU`, seletor de modo (`Eco / Balanceado / Performance`) e botão rápido **`OSD`**.
- **Widget Flutuante Universal (`mod-sense --widget`)**:
  - Janela GTK4 + Cairo translúcida sem bordas e arrastável (`dev.modsense.Widget`), pensada para funcionar perfeitamente também no **System76 COSMIC**, **GNOME** e compositores Wayland (**Hyprland/Sway**).
- **Extensão GNOME Shell (`dev.modsense@modsense.dev`)**:
  - Indicador no painel superior do GNOME (45–48) com popup glassmorphism completo, troca rápida de modo e atalhos para alternar fans ou abrir `--widget`. Instale com `mod-sense-ctl install-gnome` ou pelo botão **`Instalar GNOME`** em **Energia & Fans**.
- **Benchmark OSD em Tempo Real (`mod-sense --osd`) & Preset MangoHud `Benchmark RTSS / Afterburner`**:
  - Mini janela estilizada estilo MSI Afterburner / RivaTuner com **`GPU` (°C / % / MHz / W)**, **`MEM` (VRAM MB / MemClock MHz / %)**, **`CPU` (°C / % / MHz / W)**, **`RAM` (MB / % / Fans RPM)**, **`FPS` em tempo real (`Atual`, `Média` e `-1% Low`)**, jogo ativo e resumo de sessão **`BENCH` (FPS / Min / Méd / Máx)** com reset (`↺`).
  - **Sobreposição acima de jogos em Tela Cheia (`Always-On-Top` / `Layer.OVERLAY`)**: usa `gtk4-layer-shell` (`Layer.OVERLAY`) no Wayland (KDE Plasma 6, COSMIC, Hyprland, Sway) com arraste livre e posição salva, além de fallback automático para **KWin Scripting (`keepAbove`)** e **X11 (`_NET_WM_STATE_ABOVE`)**.
  - A captura de **`FPS` (`Atual` / `Méd` / `-1% Low`)** também alimenta automaticamente o Plasmoid KDE, o Widget Flutuante (`--widget`) e a Extensão GNOME via leitura em tempo real dos logs CSV do MangoHud (`autostart_log=1`, `log_interval=250` em `~/.local/share/mod-sense/benchmarks/`), funcionando inclusive em **segundo plano** (sem exibir o HUD do MangoHud) quando o jogo é iniciado pelo `mod-sense-launch`.
  - No menu **`⚙`** do próprio OSD (e na aba **Processos → Proton-GE & Saúde Gamer**), você ajusta em tempo real o **Tamanho da Fonte (`10–28 px`)**, a **Densidade do Fundo Glass (`0%–95%`)** e a captura oculta de FPS, podendo clicar em **`Aplicar no MangoHud In-Game`** para levar exatamente o mesmo layout/fonte/transparência/métricas (`avg,0.01`) para dentro de jogos em tela cheia exclusiva (`MANGOHUD=1`).
- **CLI & Integração Waybar / COSMIC (`mod-sense-ctl`)**:
  - Suporta `status`, `waybar` (JSON formatado com tooltip), `set-mode <eco|balanced|performance>`, `toggle-fans`, `open-app`, `toggle-widget`, `toggle-osd`, `install-kde` e `install-gnome`.

---

## Como Funciona Internamente (Arquitetura)

```mermaid
flowchart LR
    UI["GTK4 + Libadwaita + Cairo UI\n(app.py + ui/*_page.py)"]
    TEL["TelemetryMonitor 1 Hz\n(core/telemetry.py)"]
    FAN["FanCurveController + Power + CPU TDP\n(core/power_fan.py + cpu_power.py)"]
    LIB["Steam / Heroic / Lutris\n(core/steam_library.py)"]
    EXT["Mods, Saves, Gaming Focus, Cleaner\n(core/mod_manager.py, gamer_extras.py, system_tools.py)"]
    AI["OpenCode CLI / OpenRouter + Preflight\n(core/ai_assistant.py, stutter_profiler.py, preflight.py)"]
    SYS["Linux Kernel / sysfs / D-Bus\n(ACPI, linuwu_sense, RAPL/ryzenadj, DRM, nvidia-smi, systemd-inhibit)"]

    TEL -->|TelemetrySample 1 Hz| UI
    UI -->|Auto Game Mode & Modo Ativo| FAN
    FAN --> SYS
    TEL --> SYS
    UI --> LIB
    UI --> EXT
    UI --> AI
```

1. **Coleta de Telemetria (`TelemetryMonitor`)**: roda em thread separada a cada `1.0 s`, combinando `psutil`, leitura direta de nós `/sys/class/hwmon` e `/sys/class/drm` descobertos na inicialização e uma chamada consolidada ao `nvidia-smi` (quando há GPU NVIDIA), incluindo detecção de uso indevido da iGPU (`likely_using_igpu`).
2. **Controle de Energia, CPU Watts & Histerese (`FanCurveController` + `CpuPowerController`)**:
   - Alterna `powerprofilesctl`, grava `/sys/firmware/acpi/platform_profile` e mantém o `nvidia-powerd` saudável.
   - Avalia as temperaturas nos modos **`smoothed`** (média móvel de 6 s), **`max`** (máximo instantâneo) ou **`gpu_priority`** (prioriza GPU enquanto CPU < 84 °C), com pisos mínimos validados via `clamp_fan_curve()`, histerese (2 amostras para subir, -3 °C para baixar) e **fail-safe instantâneo** em leituras brutas.
   - Aplica limites de TDP/clock/boost/EPP via Intel RAPL, `ryzenadj` ou `cpufreq`, com reaplicação periódica para evitar sobrescrita pelo firmware/SMU.
3. **Wrapper de Inicialização (`bin/mod-sense-launch`)**:
   - Quando chamado pela Steam (`mod-sense-launch <appid> %command%`), lê a configuração do jogo no `config.json`, aplica o modo de energia, exporta isolamento de dGPU / `DXVK_STATE_CACHE` / `PROTON_USE_NTSYNC` / `PROTON_ENABLE_NVAPI` / `__GL_SHADER_DISK_CACHE_SIZE` / `MANGOHUD` / `DXVK_FRAME_RATE` / `WINEDLLOVERRIDES="dwmapi=n,b"`, aplica prioridade `nice -4` + `ionice`, envolve com `gamemoderun` se ativo e só cria worker próprio de fans se a GUI do **Mod Sense** não estiver aberta.
4. **Auto Game Mode & Gaming Focus (`app.py`)**:
   - Monitora `sample.active_game` continuamente. Ao detectar qualquer jogo da biblioteca em execução, aplica o modo de energia e TDP exclusivo (`cpu_tdp_watts`) configurados na aba **Jogos**, ativa o `InhibitController` (`systemd-inhibit`) e eleva prioridade de CPU/I/O do processo principal; ao fechar, libera os bloqueios e restaura para **Balanceado** (ou modo anterior).
5. **Nome de Processo Nativo**: ao iniciar, `Mod Sense` define `prctl(PR_SET_NAME)` para que tanto a aba **Processos** quanto monitores externos (`htop`, Monitor do Sistema KDE) identifiquem o processo como **`Mod Sense`** em vez de `python3`.

---

## Instalação Multi-Distro

### Pré-requisitos Principais
- Python `3.10+`
- `PyGObject` (`gi`), `GTK 4`, `Libadwaita 1`, `pycairo`, `psutil`
- `lm_sensors`, `pciutils`
- Opcionais: `nvidia-utils` (`nvidia-smi` / `nvidia-powerd`), `power-profiles-daemon` (`powerprofilesctl`), `ryzenadj` *(para limite exato de Watts/TDP em CPUs AMD Ryzen Mobile)*, `gamemode`, `mangohud`, `opencode`

### Instalação Automática (`install.sh`)

Suporta detecção automática de dependências em **Arch / CachyOS / Manjaro / EndeavourOS**, **Debian / Ubuntu / Linux Mint / Pop!_OS**, **Fedora / Nobara** e **openSUSE**:

```bash
git clone https://github.com/ormedo01/mod-sense.git
cd mod-sense

# Instalação local para o usuário (~/.local/share/mod-sense + ~/.local/bin)
./install.sh

# Ou instalação global no sistema (/usr/share/mod-sense + /usr/local/bin)
./install.sh --system

# Pular verificação/instalação de pacotes da distro
./install.sh --no-deps
```

Após instalar:
```bash
mod-sense                # Abre a interface gráfica principal
mod-sense --minimized    # Inicia minimizado na bandeja do sistema
mod-sense --widget       # Abre o Widget flutuante de área de trabalho (COSMIC/GNOME/KDE)
mod-sense --osd          # Abre a janela Benchmark OSD em tempo real
mod-sense-ctl status     # Consulta telemetria JSON ao vivo (ou 'waybar', 'set-mode', 'install-kde', 'install-gnome')
```

### Desinstalação

```bash
./uninstall.sh
```
*(Os backups dos seus mods em `~/.local/share/mod-sense/backups` e snapshots de saves são preservados por segurança.)*

---

## Gerar Pacotes Nativos da Distro

- **Arch Linux / CachyOS / Manjaro (`.pkg.tar.zst`)**:
  ```bash
  ./packaging/arch/build-pkg.sh
  sudo pacman -U packaging/arch/mod-sense-*.pkg.tar.zst
  ```
- **Debian / Ubuntu / Linux Mint / Pop!_OS (`.deb`)**:
  ```bash
  ./packaging/deb/build-deb.sh
  sudo apt install ./packaging/deb/build/mod-sense_*.deb
  ```
- **Fedora / Nobara / openSUSE (`.rpm`)**:
  Utilize a especificação [packaging/rpm/mod-sense.spec](packaging/rpm/mod-sense.spec) com `rpmbuild`.

---

## Controle Sem Senha (`Sudoers` + `Udev`)

Por padrão no Linux, escrever em `/sys/firmware/acpi/platform_profile`, `/sys/module/linuwu_sense/.../fan_speed`, `battery_limiter`, `usb_charging` ou reiniciar `nvidia-powerd` exige privilégio administrativo.

Na aba **Energia & Fans**, o botão **`Ativar Controle Sem Senha`** usa o `pkexec` (Polkit) **uma única vez** para configurar:
- Regra `/etc/sudoers.d/mod-sense` (validada com `visudo -cf`) restringindo `NOPASSWD` apenas aos caminhos específicos do hardware (`platform_profile`, `fan_speed`, `battery_limiter`, `usb_charging` e `systemctl reset-failed/restart nvidia-powerd`).
- Regra `/etc/udev/rules.d/90-mod-sense-fans.rules` adicionando seu usuário ao grupo `linuwu_sense` (quando o driver Acer `linuwu_sense` está presente).

---

## Estrutura do Repositório e Armazenamento Local

```text
mod-sense/
├── bin/
│   ├── mod-sense                  # Entrypoint CLI/GUI (--minimized / --widget / --osd)
│   ├── mod-sense-ctl              # CLI JSON, controles e saída Waybar/COSMIC
│   └── mod-sense-launch           # Wrapper Steam (%command%)
├── widgets/
│   ├── kde/dev.modsense.widget/   # Plasmoid nativo KDE Plasma 6 (QML)
│   └── gnome/dev.modsense@modsense.dev/ # Extensão GNOME Shell (45+)
├── mod_sense/
│   ├── __init__.py                # Metadados (v1.0.0)
│   ├── app.py                     # Janela Adw, Auto Game Mode, Tray, Terms
│   ├── config.py                  # Configs, limites mínimos térmicos e clamp
│   ├── core/
│   │   ├── telemetry.py           # Monitor 1 Hz (CPU, RAM, dGPU, iGPU, Fans, Disco/Rede)
│   │   ├── power_fan.py           # ACPI, powerprofilesctl, Dynamic Boost, Histerese
│   │   ├── cpu_power.py           # Limite de Watts (Intel RAPL / AMD ryzenadj) & Clock/Boost/EPP
│   │   ├── steam_library.py       # Scanner Steam / Heroic / Lutris + localconfig.vdf
│   │   ├── mod_manager.py         # Packs, mods customizados, backups, dxvk/Engine.ini
│   │   ├── stutter_profiler.py    # Profiler de quedas GPU/TGP e comparador
│   │   ├── system_tools.py        # Gerenciador de Processos e Limpeza Temporária
│   │   ├── gaming_env.py          # Proton-GE 1-clique e diagnóstico gamer
│   │   ├── gamer_extras.py        # Snapshots de Saves, MangoHud RTSS, sysctl, Limpeza Gamer
│   │   ├── preflight.py           # Checklist inicial (IA, ryzenadj/RAPL, permissões, GPU)
│   │   ├── widget_bridge.py       # Ponte 1 Hz para desktop widgets e instaladores KDE/GNOME
│   │   ├── ai_assistant.py        # OpenCode CLI + OpenRouter API / OpenAI-compatível
│   │   └── tray.py                # StatusNotifierItem DBus + XDG Autostart
│   └── ui/
│       ├── style.css              # Temas Claro/Escuro Glassmorphism
│       ├── charts.py              # Gráficos Cairo (Donut, Barras, Curva, Histórico)
│       ├── dashboard_page.py      # Aba Monitor
│       ├── desktop_osd.py         # Benchmark OSD flutuante (--osd) estilo RTSS/Afterburner
│       ├── desktop_widget.py      # Widget Flutuante GTK4/Cairo (--widget)
│       ├── power_fan_page.py      # Aba Energia & Fans
│       ├── games_page.py          # Aba Jogos
│       ├── mods_page.py           # Aba Mods
│       ├── system_page.py         # Aba Processos / Limpeza / Proton-GE / MangoHud / Kernel
│       ├── ai_page.py             # Aba IA Otimizador
│       ├── preflight_dialog.py    # Modal de Verificação Inicial do Sistema & IA
│       └── terms_dialog.py        # Modal obrigatório de Termo de Uso & Privacidade
├── packs/                         # Packs embutidos (ex.: HumanitZ PerfOpt v1.2)
├── assets/
│   ├── prints/                    # Capturas de tela exibidas neste README
│   ├── icons/                     # Ícones PNG hicolor (48 a 512 px)
│   ├── mod-sense.desktop          # Atalho de desktop XDG
│   ├── mod-sense.png / .svg       # Logotipo e ícone escalável
├── packaging/                     # Arch PKGBUILD, builder .deb e spec .rpm
├── install.sh                     # Instalador multi-distro
├── uninstall.sh                   # Desinstalador seguro
└── tests/                         # Suíte unittest automatizada (python3 -m unittest discover -s tests)
```

### Testes Automatizados
```bash
python3 -m unittest discover -s tests -v
```

### Dados do Usuário (XDG)
- Configurações: `~/.config/mod-sense/config.json`
- Chaves API LLM (permissão `0600`): `~/.config/mod-sense/secrets.json`
- Backups de mods e manifestos: `~/.local/share/mod-sense/backups/` e `manifests/`
- Snapshots de savegames: `~/.local/share/mod-sense/save_backups/`
- Logs / Sessões do Profiler & Benchmarks CSV: `~/.local/share/mod-sense/logs/` e `benchmarks/`
- Ponte de telemetria dos widgets: `~/.local/share/mod-sense/widget_state.json`

---

## Solução de Problemas (FAQ)

- **Minha GPU NVIDIA ficou limitada ao TGP base (ex.: 60 W em vez de 75 W):**
  - Isso ocorre quando o serviço `nvidia-powerd.service` cai (por exemplo por `start-limit-hit` no systemd). Abra a aba **Energia & Fans** e clique em **`Reativar Dynamic Boost`** (ou execute `sudo systemctl reset-failed nvidia-powerd && sudo systemctl start nvidia-powerd`).
- **A CPU (especialmente AMD Ryzen) está subindo demais os Watts / temperatura e acelerando as fans:**
  - Instale o `ryzenadj` (ex.: `paru -S ryzenadj` no Arch/CachyOS — a modal de **Verificação Inicial** detecta e mostra o comando adequado para sua distro) para liberar o controle exato de Watts (`STAPM / Slow / Fast PPT`) no card **Limite de Potência (Watts) & Clock da CPU**. Você também pode escolher **Média suavizada 6s** ou **Priorizar GPU** no seletor **Sensor da Curva**.
- **O card de execução mostrou `⚠ Usando iGPU` em notebook híbrido:**
  - Isso indica que o jogo está renderizando no vídeo integrado em vez da GPU dedicada NVIDIA. Na aba **Jogos**, garanta que **`Isolar placa de vídeo dedicada`** está ativado e use **`Aplicar Direto na Steam`** (ou inicie pelo botão **`Jogar pelo Mod Sense`**).
- **O Benchmark OSD (`--osd`) não aparece sobre um jogo em Fullscreen exclusivo no Wayland:**
  - No Wayland, o compositor oculta janelas flutuantes externas quando o jogo usa *Fullscreen* exclusivo. Use o jogo em **Janela sem Bordas (Borderless)** para exibir o `--osd` do GTK4, ou ative o **MangoHud** no jogo com o preset **`Benchmark RTSS / Afterburner`** (clicando em **`Aplicar no MangoHud In-Game`** no próprio OSD), que injeta diretamente na layer Vulkan/OpenGL sobre tela cheia.
- **Atualizei o Mod Sense e o widget do KDE Plasma ainda mostra um erro antigo em cache:**
  - Limpe o cache QML do Plasma e recarregue o shell: `rm -rf ~/.cache/plasmashell/qmlcache/* && systemctl --user restart plasma-plasmashell.service`.
- **A curva de fans aparece como "somente leitura / requer permissão":**
  - Clique em **`Ativar Controle Sem Senha`** no canto superior direito de **Energia & Fans**. Em notebooks que não usam `linuwu_sense` ou `hwmon PWM` gravável, o controle de rotação permanece gerenciado automaticamente pelo firmware (EC).
- **Mod com `UE4SS` / `dwmapi.dll` instalado no jogo, mas o Proton não carrega:**
  - Mantenha ativado **`Auto-injetar dwmapi.dll (UE4SS/Mods) se presente`** na aba **Jogos** e aplique as opções de inicialização na Steam (`mod-sense-launch <appid> %command%`), ou adicione `WINEDLLOVERRIDES="dwmapi=n,b" %command%`.

---

## Privacidade, Segurança e Termo de Uso

No primeiro acesso, o **Mod Sense** exibe um **Termo de Aceite e Privacidade** obrigatório (`Dialog` também acessível a qualquer momento pelo botão de informações `i` no cabeçalho):
- O aplicativo opera **100% localmente** na sua máquina, **sem telemetria, rastreamento ou envio oculto de dados pessoais**.
- Comunicação externa ocorre exclusivamente quando você aciona manualmente recursos de rede (consulta à API pública de releases do Proton-GE ou chamadas ao provedor de IA/API configurado por você).
- Alterações de sistema (curva de fans, perfis ACPI, sysctl, mods, encerramento de processos ou limpeza de arquivos) são executadas por solicitação e responsabilidade do usuário.

---

## Licença

Distribuído sob a licença **MIT** (conforme especificado em [packaging/arch/PKGBUILD](packaging/arch/PKGBUILD) e [packaging/rpm/mod-sense.spec](packaging/rpm/mod-sense.spec)).
