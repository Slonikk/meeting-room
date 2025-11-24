from pcf8575 import PCF8575 # type: ignore
import time
import asyncio
import json
import websockets # type: ignore
import os

# === Загрузка конфигурации ===
CONFIG_FILE = "config.json"

if not os.path.exists(CONFIG_FILE):
    raise FileNotFoundError(f"❌ Конфигурационный файл {CONFIG_FILE} не найден!")

with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
    config = json.load(f)

DEVICE_ID = config["pc"]
CAPABILITIES = config.get("capabilities", {})
SENSOR_COUNT = CAPABILITIES.get("sensors", 0)
RELAY_COUNT = CAPABILITIES.get("relays", 0)

print(f"✅ Загружена конфигурация:")
print(f"   ID устройства (pc): {DEVICE_ID}")
print(f"   Сенсоров: {SENSOR_COUNT}")
print(f"   Реле: {RELAY_COUNT}")
print(f"   Light (игнорируется): {CAPABILITIES.get('light')}")

# === Настройки ===
I2C_PORT = 1
PCF_ADDRESS = 0x20
POLL_INTERVAL = 0.05  # 50 мс
STATUS_INTERVAL = 5.0  # статус каждые 5 сек
WS_URL = f"ws://kabina.cariot.ru:8081?pc={DEVICE_ID}"

# Инициализация PCF8575
pcf = PCF8575(I2C_PORT, PCF_ADDRESS)

# Глобальные переменные
last_state = None
last_status_time = time.time()
websocket = None
config_sent = False  # ← флаг: отправляли ли конфиг при этом подключении


# === Вспомогательные функции ===

def state_to_json(state_list):
    """Преобразует состояние в JSON для отправки: { "pc": N, "timestamp": 1234567890, "message": { ... } }"""
    # sensors: s1, s2, ... — пины 5-8 → индексы 4-7
    sensors = {}
    for i in range(min(SENSOR_COUNT, 4)):
        pin_index = 4 + i
        sensor_key = f"s{i+1}"
        sensors[sensor_key] = 1 if state_list[pin_index] else 0

    # relays: r1, r2, ... — пины 9-16 → индексы 8-15
    relays = {}
    for i in range(min(RELAY_COUNT, 8)):
        pin_index = 8 + i
        relay_key = f"r{i+1}"
        relays[relay_key] = 1 if state_list[pin_index] else 0

    return {
        "pc": DEVICE_ID,
        "timestamp": int(time.time()),
        "message": {
            "sensors": sensors,
            "relays": relays
        }
    }


def get_config_message():
    """Формирует сообщение с конфигурацией устройства"""
    # Убираем "id" из верхнего уровня — он уже есть в "pc"
    config_copy = config.copy()
    config_copy.pop("id", None)  # удаляем, если есть — он дублируется в "pc"

    return {
        "pc": DEVICE_ID,
        "timestamp": int(time.time()),
        "message": {
            "config": config_copy
        }
    }


def pin_name_to_index(pin_name):
    """Преобразует 'relay1' → индекс 8, 'relay8' → индекс 15 и т.д."""
    if pin_name.startswith("relay") and pin_name[5:].isdigit():
        relay_num = int(pin_name[5:])
        if 1 <= relay_num <= RELAY_COUNT:
            return 8 + (relay_num - 1)
    return None


async def send_via_websocket(data):
    """Отправляет JSON через WebSocket с переподключением + отправка конфига при подключении"""
    global websocket, config_sent
    try:
        if websocket is None:
            print("[WS] Подключаюсь к серверу...")
            websocket = await websockets.connect(WS_URL)
            print("[WS] ✅ Подключено!")
            asyncio.create_task(listen_for_commands())

            # Сбрасываем флаг — новое подключение → надо отправить конфиг
            config_sent = False

        # Если конфиг ещё не отправляли — отправляем первым делом
        if not config_sent:
            config_msg = get_config_message()
            await websocket.send(json.dumps(config_msg, ensure_ascii=False))
            print(f"[WS] 📤 Отправлен конфиг: {json.dumps(config_msg)}")
            config_sent = True

        # Отправляем основное сообщение
        await websocket.send(json.dumps(data, ensure_ascii=False))
        print(f"[WS] ➡️ Отправлено: {json.dumps(data)}")

    except Exception as e:
        print(f"[WS] ❌ Ошибка отправки: {e}")
        websocket = None  # при ошибке — сбросим, чтобы переподключиться


async def listen_for_commands():
    """Слушает входящие команды от сервера (формат остаётся прежним)"""
    global websocket
    try:
        async for message in websocket:
            print(f"[WS] 📥 Получено: {message}")
            try:
                wrapper = json.loads(message)

                # Проверяем pc
                pc_id = wrapper.get("pc")
                if str(pc_id) != str(DEVICE_ID):
                    print(f"[WS] ❗ Игнор: сообщение не для pc={DEVICE_ID} (получено pc={pc_id})")
                    continue

                cmd = wrapper.get("message")
                if not isinstance(cmd, dict):
                    print(f"[WS] ❗ Нет команды в message: {cmd}")
                    continue

                # Проверяем id команды (внутри message) — как раньше
                if cmd.get("id") != DEVICE_ID:
                    print(f"[WS] ❗ Игнор: неверный id {cmd.get('id')} (ожидался {DEVICE_ID})")
                    continue

                # Обрабатываем relay1..relayN
                for key, value in cmd.items():
                    if key.startswith("relay") and isinstance(value, int) and value in (0, 1):
                        pin_index = pin_name_to_index(key)
                        if pin_index is not None:
                            current_state = list(pcf.port)
                            current_state[pin_index] = bool(value)
                            pcf.port = current_state
                            print(f"[WS] ✅ Установлено {key} = {value} (пин {pin_index + 1})")
                        else:
                            print(f"[WS] ❗ Игнор: {key} — вне диапазона (макс. relay{RELAY_COUNT})")
                    elif key.startswith("relay"):
                        print(f"[WS] ❗ Некорректное значение для {key}: {value} (должно быть 0 или 1)")

            except json.JSONDecodeError:
                print(f"[WS] ❌ Некорректный JSON: {message}")
            except Exception as e:
                print(f"[WS] ❌ Ошибка обработки команды: {e}")

    except websockets.exceptions.ConnectionClosed:
        print("[WS] 🚫 Соединение закрыто сервером.")
        websocket = None
    except Exception as e:
        print(f"[WS] ❌ Ошибка приёма: {e}")
        websocket = None


# === Основной цикл опроса ===

async def main_loop():
    global last_state, last_status_time

    print(f"Опрос PCF8575 каждые 50 мс для устройства pc={DEVICE_ID}.")
    print("Отправка изменений в WebSocket + приём команд.")
    print("Нажмите Ctrl+C для остановки.\n")

    try:
        while True:
            raw_state = pcf.port
            current_state = tuple(bool(pin) for pin in raw_state)
            current_time = time.time()

            # Проверка изменения
            if current_state != last_state:
                json_data = state_to_json(current_state)
                state_str = ''.join('1' if pin else '0' for pin in current_state)

                print(f"[ИЗМЕНЕНИЕ] {state_str} | {list(current_state)}")
                print(f"            ↳ JSON: {json_data}")

                await send_via_websocket(json_data)
                last_state = current_state

            # Периодический статус
            if current_time - last_status_time >= STATUS_INTERVAL:
                json_data = state_to_json(current_state)
                state_str = ''.join('1' if pin else '0' for pin in current_state)
                print(f"[СТАТУС   ] {state_str} | {list(current_state)}")
                await send_via_websocket(json_data)
                last_status_time = current_time

            await asyncio.sleep(POLL_INTERVAL)

    except KeyboardInterrupt:
        print("\n✅ Остановка по Ctrl+C")
    except Exception as e:
        print(f"\n❌ Общая ошибка: {e}")
    finally:
        if websocket:
            await websocket.close()
            print("[WS] Соединение закрыто.")


# === Запуск ===

if __name__ == "__main__":
    try:
        asyncio.run(main_loop())
    except KeyboardInterrupt:
        print("\n👋 Программа завершена.")

