import time
import asyncio
import websockets
import json
import threading
import signal
from rpi_ws281x import *
from pcf8575 import PCF8575
from datetime import datetime
import argparse
import os

# === Глобальные переменные ===
strip = None
pcf = None
websocket = None
connected = False
last_state = None
config_sent = False
config = None
stop_animation = False

# Текущие настройки света
current_brightness_pct = 50  # по умолчанию 50%
current_color = Color(255, 255, 255)  # белый

# === Загрузка конфигурации ===
def load_config():
    config_path = "config.json"
    if not os.path.exists(config_path):
        print(f"Ошибка: файл {config_path} не найден.")
        return None
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f"Ошибка чтения config.json: {e}")
        return None

config = load_config()
if config is None:
    raise RuntimeError("Не удалось загрузить config.json")

DEVICE_ID = config["pc"]
CAPABILITIES = config.get("capabilities", {})

# Настройки LED-ленты
LED_COUNT = CAPABILITIES.get("light", {}).get("length", 30)
LED_PIN = 18
LED_FREQ_HZ = 800000
LED_DMA = 10
LED_BRIGHTNESS = 120  # базовая яркость (макс 255) — будет динамически меняться
LED_INVERT = False
LED_CHANNEL = 0
IS_RGB = CAPABILITIES.get("light", {}).get("rgb", 1) == 1

# Настройки PCF8575
SENSOR_COUNT = CAPABILITIES.get("sensors", 0)
RELAY_COUNT = CAPABILITIES.get("relays", 0)
I2C_PORT = 1
PCF_ADDRESS = 0x20
POLL_INTERVAL = 0.05  # 50 мс

# Список доступных команд для ленты (старые анимации)
AVAILABLE_COMMANDS = {
    "colorWipe": IS_RGB,
    "theaterChase": IS_RGB,
    "rainbow": IS_RGB,
    "rainbowCycle": IS_RGB,
    "theaterChaseRainbow": IS_RGB,
    "clear": True,
}

# WebSocket URL
WS_URL = f"wss://kabina.cariot.ru?pc={DEVICE_ID}"

# === Цвета для новых команд ===
COLOR_MAP = {
    "red": (255, 0, 0),
    "green": (0, 255, 0),
    "blue": (0, 0, 255),
    "yellow": (255, 255, 0),
    "purple": (128, 0, 128),
    "orange": (255, 165, 0),
    "white": (255, 255, 255),
}

# === Вспомогательные функции ===

def get_iso_timestamp():
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

def state_to_json(state_list):
    sensors = {}
    for i in range(min(SENSOR_COUNT, 4)):
        pin_index = 4 + i
        sensor_key = str(i + 1)
        sensors[sensor_key] = 1 if state_list[pin_index] else 0

    relays = {}
    for i in range(min(RELAY_COUNT, 8)):
        pin_index = 8 + i
        relay_key = str(i + 1)
        relays[relay_key] = 1 if state_list[pin_index] else 0

    return {
        "pc": DEVICE_ID,
        "timestamp": get_iso_timestamp(),
        "payload": {
            "sensors": sensors,
            "relays": relays
        }
    }

def get_config_message():
    config_copy = config.copy()
    config_copy.pop("pc", None)
    return {
        "pc": DEVICE_ID,
        "timestamp": get_iso_timestamp(),
        "payload": {
            "config": config_copy
        }
    }

# === LED-ленты функции ===

def set_all_pixels(strip, color):
    for i in range(strip.numPixels()):
        strip.setPixelColor(i, color)
    strip.show()

def set_connection_status(connected_flag):
    global connected
    connected = connected_flag
    if connected:
        print("Установлен статус: подключено — лента зелёная")
        set_all_pixels(strip, Color(0, 255, 0))
    else:
        print("Установлен статус: не подключено — лента красная")
        set_all_pixels(strip, Color(255, 0, 0))

def colorWipe(strip, color, wait_ms=50):
    global stop_animation
    for i in range(strip.numPixels()):
        if stop_animation:
            break
        strip.setPixelColor(i, color)
        strip.show()
        time.sleep(wait_ms/1000.0)

def theaterChase(strip, color, wait_ms=50, iterations=10):
    global stop_animation
    for j in range(iterations):
        if stop_animation:
            break
        for q in range(3):
            if stop_animation:
                break
            for i in range(0, strip.numPixels(), 3):
                if i+q < strip.numPixels():
                    strip.setPixelColor(i+q, color)
            strip.show()
            time.sleep(wait_ms/1000.0)
            for i in range(0, strip.numPixels(), 3):
                if i+q < strip.numPixels():
                    strip.setPixelColor(i+q, 0)
            if stop_animation:
                break

def wheel(pos):
    if pos < 85:
        return Color(pos * 3, 255 - pos * 3, 0)
    elif pos < 170:
        pos -= 85
        return Color(255 - pos * 3, 0, pos * 3)
    else:
        pos -= 170
        return Color(0, pos * 3, 255 - pos * 3)

def rainbow(strip, wait_ms=20, iterations=1):
    global stop_animation
    for j in range(256*iterations):
        if stop_animation:
            break
        for i in range(strip.numPixels()):
            strip.setPixelColor(i, wheel((i+j) & 255))
        strip.show()
        time.sleep(wait_ms/1000.0)

def rainbowCycle(strip, wait_ms=20, iterations=5):
    global stop_animation
    for j in range(256*iterations):
        if stop_animation:
            break
        for i in range(strip.numPixels()):
            strip.setPixelColor(i, wheel((int(i * 256 / strip.numPixels()) + j) & 255))
        strip.show()
        time.sleep(wait_ms/1000.0)

def theaterChaseRainbow(strip, wait_ms=50):
    global stop_animation
    for j in range(256):
        if stop_animation:
            break
        for q in range(3):
            if stop_animation:
                break
            for i in range(0, strip.numPixels(), 3):
                if i+q < strip.numPixels():
                    strip.setPixelColor(i+q, wheel((i+j) % 255))
            strip.show()
            time.sleep(wait_ms/1000.0)
            for i in range(0, strip.numPixels(), 3):
                if i+q < strip.numPixels():
                    strip.setPixelColor(i+q, 0)
            if stop_animation:
                break

def clear(strip):
    """Выключает все светодиоды"""
    global stop_animation
    stop_animation = True
    time.sleep(0.1)
    stop_animation = False

    for i in range(strip.numPixels()):
        strip.setPixelColor(i, Color(0,0,0))
    strip.show()

def apply_light_settings(brightness_pct=None, color_tuple=None):
    """Применяет настройки яркости и цвета к ленте.
    brightness_pct: 0-100
    color_tuple: (r, g, b)
    """
    global current_brightness_pct, current_color, strip, stop_animation

    # Останавливаем все анимации
    stop_animation = True
    time.sleep(0.1)  # даём время потокам завершиться
    stop_animation = False  # сбрасываем флаг для будущих анимаций

    if brightness_pct is not None:
        current_brightness_pct = brightness_pct

    if color_tuple is not None:
        r, g, b = color_tuple
        current_color = Color(r, g, b)

    # Если яркость < 10% — выключаем ленту
    if current_brightness_pct < 10:
        clear(strip)
        return

    # Вычисляем фактическую яркость (масштабируем от 0 до 255)
    brightness = int((current_brightness_pct / 100.0) * 255)
    brightness = max(0, min(255, brightness))

    # Устанавливаем глобальную яркость ленты
    strip.setBrightness(brightness)

    # Очищаем ленту перед установкой нового цвета (на всякий случай)
    for i in range(strip.numPixels()):
        strip.setPixelColor(i, Color(0,0,0))
    strip.show()
    time.sleep(0.01)

    # Устанавливаем текущий цвет на все пиксели
    set_all_pixels(strip, current_color)

def execute_command(command, data):
    global strip
    if command not in AVAILABLE_COMMANDS or not AVAILABLE_COMMANDS[command]:
        print(f"Команда {command} недоступна для монохромной ленты.")
        return

    try:
        if command == "colorWipe":
            r = data.get("r", 255)
            g = data.get("g", 0)
            b = data.get("b", 0)
            colorWipe(strip, Color(r, g, b))

        elif command == "theaterChase":
            r = data.get("r", 127)
            g = data.get("g", 127)
            b = data.get("b", 127)
            theaterChase(strip, Color(r, g, b))

        elif command == "rainbow":
            rainbow(strip)

        elif command == "rainbowCycle":
            rainbowCycle(strip)

        elif command == "theaterChaseRainbow":
            theaterChaseRainbow(strip)

        elif command == "clear":
            clear(strip)

        else:
            print(f"Неизвестная команда: {command}")

    except Exception as e:
        print(f"Ошибка при выполнении команды {command}: {e}")

# === Обработчик WebSocket ===

async def send_via_websocket(data):
    global websocket, config_sent
    try:
        if websocket is None:
            print("[CONNECT] Подключаюсь к серверу...")
            websocket = await websockets.connect(WS_URL)
            print("[CONNECT] Подключено!")
            set_connection_status(True)
            config_sent = False

        if not config_sent:
            config_msg = get_config_message()
            await websocket.send(json.dumps(config_msg, ensure_ascii=False))
            print(f"[SEND] Отправлен конфиг: {json.dumps(config_msg)}")
            config_sent = True

        await websocket.send(json.dumps(data, ensure_ascii=False))
        print(f"[SEND] Отправлено: {json.dumps(data)}")

    except Exception as e:
        print(f"[ERROR] Ошибка отправки: {e}")
        websocket = None
        set_connection_status(False)

async def listen_for_commands():
    global websocket, current_brightness_pct, current_color
    try:
        async for message in websocket:
            if isinstance(message, bytes):
                message = message.decode('utf-8', errors='replace')
                print(f"[RECV] Декодировано из bytes: {repr(message)}")
            else:
                print(f"[RECV] Получено (сырое): {repr(message)}")

            try:
                wrapper = json.loads(message)
            except json.JSONDecodeError:
                print(f"[DEBUG] Сервер прислал НЕ JSON: {message[:100]!r}")
                if "Неизвестный агент" in message or "Unknown agent" in message:
                    print("[ERROR] Сервер отказал: Неизвестный агент")
                    await websocket.close()
                    return
                continue

            device_id = wrapper.get("pc")
            if str(device_id) != str(DEVICE_ID):
                print(f"[INFO] Игнор: сообщение не для pc={DEVICE_ID}")
                continue

            cmd = wrapper.get("payload")
            if not isinstance(cmd, dict):
                print(f"[INFO] Нет команды в payload: {cmd}")
                continue

            # Обработка get_state
            if cmd.get("command") == "get_state" and cmd.get("target") == "all":
                msg_id = wrapper.get("msg_id")
                req_timestamp = wrapper.get("timestamp")

                current_state = tuple(bool(pin) for pin in pcf.port)
                state_data = state_to_json(current_state)

                response = {
                    "msg_id": msg_id,
                    "timestamp": req_timestamp,
                    "type": "response",
                    "pc": DEVICE_ID,
                    "payload": state_data["payload"]
                }

                await websocket.send(json.dumps(response, ensure_ascii=False))
                print(f"[SEND] Отправлен ответ на get_state: {json.dumps(response)}")
                continue

            # Обработка управления реле — ИНВЕРСИЯ!
            if "relays" in cmd and isinstance(cmd["relays"], dict):
                for relay_num_str, value in cmd["relays"].items():
                    if not relay_num_str.isdigit():
                        continue
                    relay_num = int(relay_num_str)
                    if relay_num < 1 or relay_num > RELAY_COUNT:
                        continue
                    if not isinstance(value, int) or value not in (0, 1):
                        continue

                    pin_index = 8 + (relay_num - 1)
                    current_state = list(pcf.port)
                    # Инверсия: 0 → True (включено), 1 → False (выключено)
                    current_state[pin_index] = (value == 1)
                    pcf.port = current_state
                    state_str = "ВКЛ" if value == 0 else "ВЫКЛ"
                    print(f"[INFO] Установлено relay{relay_num} = {state_str} (пин {pin_index + 1})")

            # Обработка команд для LED-ленты — через поле "command"
            if "command" in cmd:
                command = cmd["command"]
                thread = threading.Thread(target=execute_command, args=(command, cmd))
                thread.start()

            # Обработка нового формата: {"light": {"brightness": 50, "color": "red"}}
            if "light" in cmd and isinstance(cmd["light"], dict):
                light_settings = cmd["light"]
                brightness_pct = None
                color_tuple = None

                if "brightness" in light_settings:
                    try:
                        brightness_pct = int(light_settings["brightness"])
                        brightness_pct = max(0, min(100, brightness_pct))  # ограничиваем 0-100
                    except (ValueError, TypeError):
                        print(f"[WARN] Некорректное значение brightness: {light_settings['brightness']}")

                if "color" in light_settings:
                    color_name = light_settings["color"].lower()
                    if color_name in COLOR_MAP:
                        color_tuple = COLOR_MAP[color_name]
                    else:
                        print(f"[WARN] Неизвестный цвет: {color_name}")

                # Применяем настройки — даже если задано только одно
                apply_light_settings(brightness_pct, color_tuple)

    except websockets.exceptions.ConnectionClosed:
        print("[CONNECT] Соединение закрыто сервером.")
        websocket = None
        set_connection_status(False)
    except Exception as e:
        print(f"[ERROR] Ошибка приёма: {e}")
        websocket = None
        set_connection_status(False)

# === Основной цикл опроса сенсоров ===

async def poll_sensors_loop():
    global last_state
    print(f"Опрос PCF8575 каждые {POLL_INTERVAL} сек.")
    try:
        while True:
            if websocket is None:
                await asyncio.sleep(1)
                continue

            raw_state = pcf.port
            current_state = tuple(bool(pin) for pin in raw_state)

            if current_state != last_state:
                json_data = state_to_json(current_state)
                state_str = ''.join('1' if pin else '0' for pin in current_state)
                print(f"[CHANGE] {state_str} | {list(current_state)}")
                print(f"         ↳ JSON: {json_data}")
                await send_via_websocket(json_data)
                last_state = current_state

            await asyncio.sleep(POLL_INTERVAL)

    except asyncio.CancelledError:
        print("[INFO] poll_sensors_loop остановлен.")
    except Exception as e:
        print(f"[ERROR] poll_sensors_loop: {e}")

# === Функция для корректного завершения ===

def turn_off_all():
    """Выключает всё: реле и ленту"""
    global strip, pcf
    print("Выключение всех устройств...")

    # 1. ВЫКЛЮЧАЕМ все реле (пины 8-15 → True, потому что инверсия: True = выключено физически)
    if pcf is not None:
        try:
            current = list(pcf.port)
            for i in range(8, 8 + min(RELAY_COUNT, 8)):
                current[i] = True  # ← True = выключено (инверсия!)
            pcf.port = current
            print("Все реле выключены.")
        except Exception as e:
            print(f"Ошибка при выключении реле: {e}")

    # 2. Очищаем LED-ленту
    if strip is not None:
        try:
            clear(strip)
            print("LED-лента очищена.")
        except Exception as e:
            print(f"Ошибка при очистке ленты: {e}")

def cleanup_and_exit(signum=None, frame=None):
    print("\nЗавершение работы...")
    turn_off_all()
    if websocket is not None:
        asyncio.create_task(websocket.close())
        print("WebSocket закрыт.")
    exit(0)

# === Основная программа ===

async def main():
    global strip, pcf, current_brightness_pct, current_color

    # Инициализация LED-ленты
    strip = Adafruit_NeoPixel(LED_COUNT, LED_PIN, LED_FREQ_HZ, LED_DMA, LED_INVERT, LED_BRIGHTNESS, LED_CHANNEL)
    strip.begin()

    # При запуске — белый цвет, 50% яркости
    current_brightness_pct = 50
    current_color = Color(255, 255, 255)
    apply_light_settings()  # применяем настройки

    set_connection_status(False)  # Красный — ожидание подключения

    # Инициализация PCF8575
    try:
        pcf = PCF8575(I2C_PORT, PCF_ADDRESS)
        # Устанавливаем первоначальное состояние: все реле выключены (False = выключено физически)
        initial_state = [True] * 16
        pcf.port = initial_state
        last_state = tuple(initial_state)
        print("PCF8575 инициализирован.")
    except Exception as e:
        print(f"Ошибка инициализации PCF8575: {e}")
        return

    # Регистрация обработчиков сигналов
    signal.signal(signal.SIGINT, cleanup_and_exit)
    signal.signal(signal.SIGTERM, cleanup_and_exit)

    # Запуск фоновых задач
    poll_task = asyncio.create_task(poll_sensors_loop())

    # Основной цикл подключения
    while True:
        try:
            await send_via_websocket({"ping": "init"})
            if websocket:
                await listen_for_commands()
            else:
                await asyncio.sleep(5)
        except Exception as e:
            print(f"[MAIN LOOP ERROR] {e}")
            await asyncio.sleep(5)

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('-c', '--clear', action='store_true', help='clear the display on exit (deprecated)')
    args = parser.parse_args()

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        cleanup_and_exit()
    except Exception as e:
        print(f"Необработанная ошибка: {e}")
        turn_off_all()
        exit(1)
