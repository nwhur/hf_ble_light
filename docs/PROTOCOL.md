# HF BLE Light (`com.hf.ble_light` v2.4.6) 프로토콜 역설계 문서

대상 APK: `com.hf.ble_light_2.4.6_2021.apk` (앱 내부 패키지명: `flutter_zhimeidengkong` / `com.hf.ble_light`)

## 1. BLE 전송 계층 (APK 동작 분석)

디컴파일된 `io/flutter/plugins/BleMethodCallHandlerImpl.java` 및 `utils/AdvertiseManager.java`에서 확인된 Android 앱의 BLE 송출 방식은 다음과 같습니다.

1. **단방향 BLE Advertising (비연결형 제어)**
   - GATT 연결(`BluetoothGatt`)을 사용하지 않고, BLE Advertising 패킷만 브로드캐스트합니다.
2. **AD Structure 인코딩 (`AdvertiseManager.createAdvertiseData`)**
   - `MsgManager.msgPacker()`가 생성한 바이트 배열(26바이트 또는 10바이트)을 2바이트씩 묶어 **16-bit Service UUID (`AD Type = 0x03`, Complete List of 16-bit Service Class UUIDs)** 로 추가합니다.
   - `26바이트` 페이로드 기준 실제 전파되는 AD Payload(최대 31바이트):
     - `02 01 1A` (Flags: LE General Discoverable + BR/EDR Not Supported)
     - `1B 03` (Length = 27, AD Type = `0x03`)
     - `<26 bytes payload>` (13개의 16-bit Service UUID 리틀 엔디언 배치)
3. **송출 설정 및 타이밍 (`AdvertiseManager.sendAdvertise`)**
   - `AdvertiseMode`: `ADVERTISE_MODE_LOW_LATENCY` (모드 `2`, 약 100ms 간격)
   - `TxPowerLevel`: `ADVERTISE_TX_POWER_HIGH` (레벨 `3`)
   - `Connectable`: `true`
   - **반복/지속 시간**: `msgPacker()`가 반환한 패킷 리스트를 **13회 반복**하여 큐에 넣고, 각 패킷을 **100ms** 동안 송출한 뒤 중지(`stopToSend()`)하고 다음 패킷을 송출합니다.
     - 1종 패킷(`type == 4`): `13 * 100ms = 1.3s`
     - 2종 패킷(`type == 1, 2, 3`): `26 * 100ms = 2.6s` (패킷 A 100ms -> 패킷 B 100ms 교대 송출)

---

## 2. 패킷 인코더 구조 (`com.hf.liblight`)

`MsgManager.msgPacker(type, addr, group, cmd, sub_cmd, params)`는 `type` 값(`1..4`)에 따라 최대 2개의 프로토콜 패킷을 생성합니다.

| `type` | 생성되는 패킷 리스트 | Java 구현 클래스 |
| :--- | :--- | :--- |
| `1` | `HF` (26B) + `V0` (10B) | `com.hf.liblight.b.b.a` + `com.hf.liblight.b.c.a` |
| `2` | `HF` (26B) + `Deli16` (26B) | `com.hf.liblight.b.b.a` + `com.hf.liblight.b.a` |
| `3` | `HF` (26B) + `FTD` (26B) | `com.hf.liblight.b.b.a` + `com.hf.liblight.b.b` |
| `4` | `EC` (26B) | `com.hf.liblight.b.a.a` |

### 2.1 `HF` (`HFKJ`, 26바이트) — `zhimei_v1` 계열 호환 포맷

`com.hf.liblight.b.b.a()` 구현 분석:

1. **헤더 / 푸터**
   - 바이트 `0..3`: `0x48 0x46 0x4B 0x4A` (`"HFKJ"`)
   - 바이트 `4..19`: 암호화/난독화된 16바이트 본문
   - 바이트 `20..25`: 고정 푸터 `0x10 0x11 0x12 0x13 0x14 0x15`

2. **16바이트 평문 구조**
   - `[0]`: `0xFF`
   - `[1]`: `rand` (`0..254` 난수)
   - `[2]`: `seq` (패킷 시퀀스 카운터 하위 1바이트)
   - `[3..6]`: `device_id` (4바이트 Little-Endian; 앱은 `addr[1] &= 0xF0`, `addr[2] = 0`, `addr[3] = 0`으로 설정)
   - `[7]`: `ctrl_code` (명령 코드)
   - `[8]`: `group` (`1..15`, 범위 밖이면 `0xFF`)
   - `[9]`: `0xFF`
   - `[10]`: `seq` (`[2]`와 동일)
   - `[11..13]`: `ctrl_para[0..2]` (단, 페어링 `ctrl_code == 0xB4`일 때 `[11] = 0xAA`, `[12] = 0x66`, `[13] = 0x55`)
   - `[14..15]`: `CRC-16/CCITT-FALSE (init=0, poly=0x1021)` over `plain[0..12]` (13바이트, Java `signed byte << 8` 기반, Little-Endian 저장)

3. **2단계 매트릭스 난독화 (`XTEA` 키 테이블 기반)**
   - 키 테이블 `B` (16바이트): 상수 시드 `c`를 XTEA-32 복호화(키: `b"!hIflIngCypcal@#"`)하여 생성:
     `1d 04 11 20 98 75 28 46 0b af 43 ac d6 be 89 8e`
   - 변환 함수 `apply_matrix(buf, offset, length, seed)`:
     - `pivot = B[((buf[offset + 1] >> 4) & 0xF) ^ (buf[offset + 1] & 0xF)]`
     - `buf[offset + i] = ((buf[offset + i] ^ pivot) + B[(i + seed) & 0xF]) & 0xFF`
   - 적용 순서:
     1. `ctrl_code != 0xB4`인 경우 `plain[9..13]`(5바이트)에 `apply_matrix(..., seed=0xAA)` 적용
     2. `plain[0..12]`로 CRC-16 계산 후 `plain[14..15]`에 기록
     3. 전체 `plain[0..15]`(16바이트)에 `apply_matrix(..., seed=86)` 적용

### 2.2 기타 패킷 포맷 (`V0`, `Deli16`, `FTD`, `EC`)

- **`V0` (`com.hf.liblight.b.c.a`, 10바이트)**:
  `[0x55, group, seq, id0, id1, ctrl_code, para0, para1, para2, sum(0..8) & 0xFF]`
- **`Deli16` (`com.hf.liblight.b.a`, 26바이트)**:
  `0x71 0x0F 0x55 0xCC 0x55 0xAA` + XOR된 8바이트 + 비트반전 CRC-16을 BLE 채널 63/37 LFSR 화이트닝 후 앞 16바이트 + `10..19` 푸터 구성.
- **`FTD` (`com.hf.liblight.b.b`, 26바이트)**:
  `AA 98 43 AF 0B 46 46 46` + 제어 필드 + 이중 CRC-16 후 비트반전 및 BLE 채널 37 LFSR 화이트닝.
- **`EC` (`com.hf.liblight.b.a.a`, 26바이트)**:
  `HFK` 헤더 + 패리티 바이트가 삽입된 23바이트 프레임을 23바이트 상수 테이블과 XOR.

---

## 3. 지원 명령어 매핑 (`com.hf.liblight.a`)

| 기능 | `cmd` | `sub` | HF `ctrl_code` | 파라미터 (`para[0..2]`) | 비고 |
| :--- | :---: | :---: | :---: | :--- | :--- |
| **페어링 (Pair)** | 1 | 1 | `0xB4` | `AA 66 55` | 전원 인가 직후 페어링 |
| **전원 끄기 (Off)** | 2 | 1 | `0xB2` | `00 00 00` | 전체 끄기 |
| **전원 켜기 (On)** | 3 | 1 | `0xB3` | `00 00 00` | 전체 켜기 |
| **색온도 (Color Temp)** | 11 | 1 | `0xB7` | `00, hi, lo` | `(hi << 8) \| lo` = `0..1000` |
| **밝기 (Brightness)** | 12 | 1 | `0xB5` | `00, hi, lo` | `(hi << 8) \| lo` = `0..1000` |
| **밝기 50% / 100%** | 18/19 | 1 | `0xB5` | `arg0, 01 F4` / `arg0, 03 E8` | 단축 명령 |
| **주광색 100% (Cold)** | 22 | 1 | `0xA2` | `FA 00 00` | 250, 0, 0 |
| **전구색 100% (Warm)** | 21 | 1 | `0xA3` | `00 FA 00` | 0, 250, 0 |
| **주백색 100% (Both)** | 23 | 1 | `0xA4` | `FA FA 00` | 250, 250, 0 |
| **야간등 (Night)** | 24 | 1 | `0xA1` | `19 19 00` | 25, 25, 0 (10%) |
| **메인 조명 On / Off** | 25 | 2 / 1 | `0xA6` | `02 00 00` / `01 00 00` | 보조/팬 겸용 모델용 |
| **색온도 모드 순환** | 27 | 1/2/3 | `0xA7` | `01..03, 00, 00` | Cold / Warm / Both |
| **RGB 색상** | 13 | 1 | `0xCA` | `R, G, B` | `0..255` |
| **페어링 해제 (Unpair)** | 92 | 1 | `0xB0` | `00 00 00` | 등록 해제 |

---

## 4. 기존 `ble_adv` (`zhimei_v1`) 구조와의 비교 및 트러블슈팅

예시 파라미터(`device_id = 0x1234` / `4660`, `group = 1`, `seq = 1`, `ctrl_code = 0xB5`, `para = 00 01 8C`, `rand = 0x42`)로 인코딩된 송출 패킷:
`02011A1B0348464B4AFFB034CB7DD4FE5BB2A4B6F6FC59D962101112131415`

APK의 `HF` (`com.hf.liblight.b.b.a`) 알고리즘으로 복호화한 결과:
- `prefix = 0xFF`, `rand = 0x42`, `seq = 1`
- `device_id = 34 12 00 00` (`0x1234` = `4660`)
- `ctrl_code = 0xB5` (밝기 제어)
- `group = 0x01`
- `ctrl_para = 00 01 8C` (`0x018C` = `396 / 1000` 밝기)
- `CRC-16 = 0xC569` (일치)

### 왜 `ble_adv`에서 제어가 자주 실패했는가?
1. **Extended Advertising 오류 (`0x2039 / 0x42`)**:
   - 일부 Realtek 어댑터(예: RTL8761BU)가 `Extended Adv Available: True`를 보고하자 `ble_adv`가 Extended Advertising(`0x2036`, `0x2037`, `0x2039`)을 강제 사용했고, 진단 로그에 `HCI command 0X2039 failed with return code 0X42`(`Unknown Advertising Identifier`) 오류가 발생할 수 있습니다.
   - `ble_adv`는 `extended_adv == True`일 때 BlueZ Kernel MGMT(`mgmt_adv`)나 Legacy Advertising(`0x2006`/`0x2008`/`0x200A`)을 사용하지 않습니다.
2. **APK와의 송출 방식 차이**:
   - Android 앱(`AdvertiseManager`)은 `setLegacyMode(true)` / Legacy Advertising(31바이트 `ADV_IND`)으로 **100ms 단위 반복 송출(13회)**을 수행하며, 호환 모드(`type=1/2/3`)에서는 2종 패킷을 교차 송출합니다.
   - 반면 `ble_adv`는 raw HCI 소켓에서 자체 LE 스캔과 Extended Advertising을 번갈아 제어하고, 실패 시 `HCI_RESET(0x0C03)`까지 호출하여 호스트 BlueZ 스택과 충돌 가능성이 있습니다.

### `hf_ble_light`의 해결 방향
- **BlueZ Kernel MGMT API (`MGMT_OP_ADD_EXT_ADV_PARAMS` / `MGMT_OP_ADD_ADVERTISING`)를 기본 전송 계층으로 사용**하여 Linux 커널/BlueZ가 로컬 어댑터의 스캔과 광고를 안전하게 다중화하도록 합니다(자체 raw HCI 스캔 및 `HCI_RESET` 미사용).
- 옵션으로 **`legacy_hci`**(`0x2006`/`0x2008`/`0x200A`) 모드도 제공합니다.
- APK의 패킷 다중 송출 모드(`hf`, `hf_v0`, `hf_deli16`, `hf_ftd`, `ec`) 및 송출 횟수/지속시간 설정을 지원합니다.
