# HF BLE Light (HACS 커스텀 통합)

`com.hf.ble_light_2.4.6_2021.apk` (`flutter_zhimeidengkong` / `com.hf.liblight`) 앱의 BLE 제어 프로토콜을 역설계하여 제작한 Home Assistant용 HACS 커스텀 통합입니다.

프로토콜 상세 분석 내용은 [docs/PROTOCOL.md](docs/PROTOCOL.md)를 참고하세요.

## 주요 특징

- **APK 프로토콜 100% 재현**: `HF` (`HFKJ`), `V0`, `Deli16`, `FTD`, `EC` 패킷 인코더 및 XTEA 기반 매트릭스 난독화/CRC-16 구현.
- **안정적인 BlueZ Kernel MGMT 전송 (`mgmt`) & ESPHome 프록시 전송 (`esphome`)**:
  - 기존 `ble_adv`가 일부 Bluetooth 어댑터(예: Realtek RTL8761BU)에서 Extended Advertising(`0x2039`) 실패(`0x42`) 및 자체 HCI 스캔/`HCI_RESET` 충돌을 일으키는 문제를 피하기 위해, 리눅스 커널 BlueZ MGMT API(`MGMT_OP_ADD_ADVERTISING` / `0x0054`/`0x0055`)를 기본 전송 계층으로 사용합니다.
  - 필요 시 옵션에서 `legacy_hci` (`0x2006`/`0x2008`/`0x200A`) 또는 `esphome`([docs/esphome_ble_adv_tx.yaml](docs/esphome_ble_adv_tx.yaml) 기반 원격 ESPHome BLE 프록시 송출) 모드로 전환할 수 있습니다.
- **Home Assistant 네이티브 엔티티**:
  - `light`: 전원 On/Off, 밝기(1~255), 색온도(Kelvin), 효과(`night_light`, `cold_full`, `warm_full`, `neutral_full`), 재시작 후 상태 복원(`RestoreEntity`).
  - `button`: 페어링(Pair), 페어링 해제(Unpair) 버튼 엔티티.
- **즉시 UI 반영 및 연속 조작 큐 최적화**: 명령 호출 즉시 HA 상태를 갱신하고, 백그라운드 전송 큐에서 밝기/색온도 슬라이더 연속 조작 시 대기 패킷을 최신 값으로 병합(coalescing)합니다.

---

## 설치 방법

### 방법 A: GitHub HACS 커스텀 저장소 등록 (권장)
1. Home Assistant **HACS** → 우측 상단 메뉴(⋮) → **사용자 지정 리포지토리(Custom repositories)** 로 이동합니다.
2. 이 저장소 URL을 입력하고 카테고리에서 **통합(Integration)** 을 선택해 추가합니다.
3. `HF BLE Light`를 다운로드한 뒤 Home Assistant를 재시작합니다.

### 방법 B: 직접 파일 복사
1. `custom_components/hf_ble_light` 폴더 전체를 Home Assistant 설정 디렉터리의 `/config/custom_components/hf_ble_light` 경로에 복사합니다 (Samba, SSH, 또는 File editor 앱 활용).
2. Home Assistant를 재시작합니다.

---

## 초기 설정 가이드

### 1. 기존 기기 ID 그대로 사용하기 (재페어링 불필요)
Home Assistant **설정 → 기기 및 서비스 → 통합 구성요소 추가 → HF BLE Light** 선택 후 아래 값을 입력합니다.

- **조명 이름**: 원하는 조명 이름 입력 (예: `거실 조명`)
- **블루투스 어댑터**: 로컬 Bluetooth 어댑터 선택 (예: `AA:BB:CC:DD:EE:FF` 또는 `AUTO`)
- **기기 ID**: 기존 기기 ID 입력 (예: `12345`, 기존 `ble_adv`의 `forced_id`와 동일)
- **그룹 번호**: `1`
- **프로토콜 모드**: `hf_deli16` 또는 `hf` (기기 호환성에 따라 옵션에서 변경 가능)
- **전송 방식**: `mgmt` (로컬 어댑터) 또는 `esphome` (ESPHome 프록시 사용 시 [docs/esphome_ble_adv_tx.yaml](docs/esphome_ble_adv_tx.yaml) 적용 후 `<node_name>_ble_adv_tx` 입력)

> **중요 안내 (테스트 시 주의사항):**
> 동일한 로컬 Bluetooth 어댑터를 기존 `ble_adv` 통합이 계속 점유하면서 `HCI_RESET` 및 스캔 토글을 수행하면 새 통합의 전송에도 간섭이 생길 수 있습니다. `hf_ble_light`를 테스트할 때는 기존 `ble_adv` 통합을 **일시 중지(비활성화)** 또는 제거한 뒤 테스트해 주세요.

### 2. 새로 페어링하기
1. 통합 추가 시 자동 생성된 **기기 ID**를 그대로 두고 등록합니다.
2. 조명의 벽 스위치를 껐다가 다시 켠 직후(보통 3~5초 이내), HA 기기 페이지의 **페어링 (Pair)** 버튼을 누릅니다.
3. 조명이 깜빡이며 응답하면 페어링이 완료된 것입니다.
