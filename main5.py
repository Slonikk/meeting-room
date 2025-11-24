#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import time
import asyncio
import websockets
import json
import threading
import signal
from rpi_ws281x import *
from pcf8575 import PCF8575
from datetime import datetime, timezone
import argparse
import os
import uuid

# === Глобальные переменные ===
strips = {}  # {"strip1": Adafruit_NeoPixel, "strip2": ...}
pcf = None
websocket = None
connected = False
last_sensor_states = None
config_sent = False
config = None
stop_animation = False

# Текущие настройки света — по лентам
current_brightness_pct = {"strip1": 50, "strip2": 50}
current_color = {"strip1": Color(255, 255, 255), "strip2": Color(255, 255, 255)}

# Маппинги устройств
sensor_name_to_pin = {}
relay_name_to_pin = {}
pin_to_sensor_name = {}
pin_to_relay_name = {}

# === Описания событий сенсоров ===
SENSOR_DESCRIPTIONS = {
    "door": {
        1: "Дверь открыта",
        0: "Дверь закрыта"
    },
    "motion": {
        1: "Сработал датчик движения",
        0: "Нет движения"
    },
    "smoke": {
        1: "Сработал датчик дыма",
        0: "Нет задымления"
    },
    "volume": {
        1: "Сработал датчик объёма",
        0: "Объём - нет изменений"
    }
}

# === Загрузка конфигурации ===
def load_config():
    config_path = "config2.json"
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

# Настройки общие для лент
LED_FREQ_HZ = 800000
LED_DMA = 10
LED_BRIGHTNESS = 120  # начальная яркость (будет переопределена)
LED_INVERT = False

# Пины GPIO для лент
STRIP_PINS = {
    "strip1": 18,
    "strip2": 13
}

# Настройки PCF8575
I2C_PORT = 1
PCF_ADDRESS = 0x20
POLL_INTERVAL = 0.05  # 50 мс

# Список доступных команд для ленты
AVAILABLE_COMMANDS = {
    "colorWipe": True,
    "theaterChase": True,
    "rainbow": True,
    "rainbowCycle": True,
    "theaterChaseRainbow": True,
    "clear": True,
}

# WebSocket URL — pc используется ТОЛЬКО здесь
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
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def build_device_mappings():
    """Строит маппинги имён устройств → пинов и обратно"""
    global sensor_name_to_pin, relay_name_to_pin, pin_to_sensor_name, pin_to_relay_name

    sensors_config = CAPABILITIES.get("sensors", {})
    relays_config = CAPABILITIES.get("relays", {})

    sensor_name_to_pin.clear()
    relay_name_to_pin.clear()
    pin_to_sensor_name.clear()
    pin_to_relay_name.clear()

    for name, num in sensors_config.items():
        pin = 4 + (num - 1)
        sensor_name_to_pin[name] = pin
        pin_to_sensor_name[pin] = name

    for name, num in relays_config.items():
        pin = 8 + (num - 1)
        relay_name_to_pin[name] = pin
        pin_to_relay_name[pin] = name

    print(f"[INIT] Сенсоры: {sensor_name_to_pin}")
    print(f"[INIT] Реле: {relay_name_to_pin}")

def get_current_sensor_states():
    """Возвращает текущее состояние сенсоров по именам: {'door': 1, ...}"""
    if pcf is None:
        return {}
    state_list = tuple(bool(pin) for pin in pcf.port)
    sensors = {}
    for name, pin in sensor_name_to_pin.items():
        sensors[name] = 1 if state_list[pin] else 0
    return sensors

def get_current_state_by_name():
    """Возвращает состояние всех устройств по именам (для get_state)"""
    if pcf is None:
        return {"sensors": {}, "relays": {}}

    state_list = tuple(bool(pin) for pin in pcf.port)

    sensors = {}
    for name, pin in sensor_name_to_pin.items():
        sensors[name] = 1 if state_list[pin] else 0

    relays = {}
    for name, pin in relay_name_to_pin.items():
        relays[name] = 1 if state_list[pin] else 0

    return {"sensors": sensors, "relays": relays}

def get_description(sensor_name, value):
    """Возвращает описание для сенсора"""
    if sensor_name in SENSOR_DESCRIPTIONS:
        return SENSOR_DESCRIPTIONS[sensor_name].get(value, f"{sensor_name}: {value}")
    state_str = "активно" if value else "неактивно"
    return f"Сенсор {sensor_name} {state_str}"

def create_sensor_event(sensor_name, value):
    """Создаёт событие для сенсора"""
    return {
        "msg_id": str(uuid.uuid4()),
        "type": "event",
        "timestamp": get_iso_timestamp(),
        "payload": {
            "event_type": "alarm",
            "source": sensor_name,
            "value": bool(value),
            "description": get_description(sensor_name, value)
        }
    }

def get_config_message():
    config_copy = config.copy()
    config_copy.pop("pc", None)
    return {
        "timestamp": get_iso_timestamp(),
        "payload": {
            "config": config_copy
        }
    }

def create_command_response(msg_id, status, current_state=None, error_details=None):
    response = {
        "msg_id": msg_id,
        "timestamp": get_iso_timestamp(),
        "type": "response",
        "payload": {
            "status": status
        }
    }
    if current_state is not None:
        response["payload"]["current_state"] = current_state
    if error_details:
        response["payload"]["error_details"] = error_details
    return response

# === LED-ленты функции ===

def set_all_pixels(strip, color):
    for i in range(strip.numPixels()):
        strip.setPixelColor(i, color)
    strip.show()

def set_connection_status(connected_flag):
    global connected
    connected = connected_flag
    color = Color(0, 255, 0) if connected else Color(255, 0, 0)
    for strip in strips.values():
        set_all_pixels(strip, color)
    print(f"Установлен статус: {'подключено' if connected else 'не подключено'} — ленты {'зелёные' if connected else 'красные'}")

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
    global stop_animation
    stop_animation = True
    time.sleep(0.1)
    stop_animation = False
    for i in range(strip.numPixels()):
        strip.setPixelColor(i, Color(0,0,0))
    strip.show()

def apply_light_settings(strip_name, brightness_pct=None, color_tuple=None):
    global current_brightness_pct, current_color, strips, stop_animation

    if strip_name not in strips:
        print(f"Лента {strip_name} не инициализирована")
        return

    strip = strips[strip_name]

    stop_animation = True
    time.sleep(0.1)
    stop_animation = False

    if brightness_pct is not None:
        current_brightness_pct[strip_name] = brightness_pct
    if color_tuple is not None:
        r, g, b = color_tuple
        current_color[strip_name] = Color(r, g, b)

    brightness_pct_now = current_brightness_pct[strip_name]
    if brightness_pct_now < 10:
        clear(strip)
        return

    brightness = int((brightness_pct_now / 100.0) * 255)
    brightness = max(0, min(255, brightness))
    strip.setBrightness(brightness)

    for i in range(strip.numPixels()):
        strip.setPixelColor(i, Color(0,0,0))
    strip.show()
    time.sleep(0.01)
    set_all_pixels(strip, current_color[strip_name])

def execute_command(strip_name, command, data):
    if strip_name not in strips:
        print(f"Лента {strip_name} не найдена")
        return

    strip = strips[strip_name]

    if command not in AVAILABLE_COMMANDS or not AVAILABLE_COMMANDS[command]:
        print(f"Команда {command} недоступна.")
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
        print(f"Ошибка при выполнении команды {command} на {strip_name}: {e}")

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

async def unlock_relay():
    """Функция для выполнения операции unlock для реле 'lock'."""
    if "lock" not in relay_name_to_pin:
        print("[UNLOCK] Ошибка: реле 'lock' не найдено в конфигурации.")
        return

    pin = relay_name_to_pin["lock"]
    print(f"[UNLOCK] Выполняется unlock для реле 'lock' (пин {pin})")

    # 1. Включить реле (отправить False в PCF8575, т.к. инверсия)
    current_state = list(pcf.port)
    # Принудительно установить биты сенсоров (0-7) в 1 перед изменением
    for sensor_pin_num in range(8):
        if sensor_pin_num in pin_to_sensor_name:
            current_state[sensor_pin_num] = True
    # Установить пин реле в False (включить реле)
    current_state[pin] = False
    # Установить младший байт в 0xFF
    low_byte = 0xFF
    high_byte = 0
    for i in range(8):
        if current_state[i + 8]:  # pcf.port[i+8] for high byte (pins 8-15)
            high_byte |= (1 << i)
    port_value_16bit = (high_byte << 8) | low_byte
    print(f"[UNLOCK I2C] Установка реле 'lock' в ON: 0x{port_value_16bit:04X} (binary: {port_value_16bit:016b})")
    pcf.port = current_state
    print(f"[UNLOCK] Реле 'lock' (пин {pin}) включено.")

    # 2. Подождать 100 мс (0.1 секунды)
    await asyncio.sleep(0.1)

    # 3. Отключить реле (отправить True в PCF8575, т.к. инверсия)
    current_state = list(pcf.port)
    # Принудительно установить биты сенсоров (0-7) в 1 перед изменением
    for sensor_pin_num in range(8):
        if sensor_pin_num in pin_to_sensor_name:
            current_state[sensor_pin_num] = True
    # Установить пин реле в True (выключить реле)
    current_state[pin] = True
    # Установить младший байт в 0xFF
    low_byte = 0xFF
    high_byte = 0
    for i in range(8):
        if current_state[i + 8]:  # pcf.port[i+8] for high byte (pins 8-15)
            high_byte |= (1 << i)
    port_value_16bit = (high_byte << 8) | low_byte
    print(f"[UNLOCK I2C] Установка реле 'lock' в OFF: 0x{port_value_16bit:04X} (binary: {port_value_16bit:016b})")
    pcf.port = current_state
    print(f"[UNLOCK] Реле 'lock' (пин {pin}) выключено. Операция unlock завершена.")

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

            msg_id = wrapper.get("msg_id")
            cmd_payload = wrapper.get("payload")

            if not isinstance(cmd_payload, dict):
                if msg_id:
                    resp = create_command_response(msg_id, "invalid_command", error_details="payload must be object")
                    await websocket.send(json.dumps(resp, ensure_ascii=False))
                continue

            command_type = cmd_payload.get("command")

            # === Обработка unlock ===
            if command_type == "unlock":
                # Проверяем, есть ли реле 'lock'
                if "lock" not in relay_name_to_pin:
                    error = "No 'lock' relay configured."
                    print(f"[ERROR] {error}")
                    if msg_id:
                        resp = create_command_response(msg_id, "error", error_details=error)
                        await websocket.send(json.dumps(resp, ensure_ascii=False))
                    continue

                # Запускаем операцию unlock в отдельной задаче, чтобы не блокировать приём других команд
                asyncio.create_task(unlock_relay())
                
                # Отправляем подтверждение, что команда принята
                if msg_id:
                    resp = create_command_response(msg_id, "success", current_state={})
                    await websocket.send(json.dumps(resp, ensure_ascii=False))
                print(f"[INFO] Команда unlock для 'lock' принята и запущена.")
                continue

            # === Обработка get_state ===
            if command_type == "get_state":
                target = cmd_payload.get("target")
                full_state = get_current_state_by_name()
                
                if target == "all":
                    payload = full_state
                elif target == "sensors":
                    payload = {"sensors": full_state["sensors"]}
                elif target == "relays":
                    payload = {"relays": full_state["relays"]}
                else:
                    # Неизвестный target — ошибка
                    if msg_id:
                        resp = create_command_response(
                            msg_id,
                            "invalid_command",
                            error_details=f"Unsupported target for get_state: {target}. Use 'all', 'sensors', or 'relays'."
                        )
                        await websocket.send(json.dumps(resp, ensure_ascii=False))
                    continue

                response = {
                    "msg_id": msg_id,
                    "timestamp": get_iso_timestamp(),
                    "type": "response",
                    "payload": payload
                }
                await websocket.send(json.dumps(response, ensure_ascii=False))
                print(f"[SEND] Отправлен ответ на get_state (target={target}): {json.dumps(response)}")
                continue

            # === Обработка set_output (реле) ===
            if command_type == "set_output":
                target = cmd_payload.get("target")
                value = cmd_payload.get("value")

                if target not in relay_name_to_pin:
                    error = f"Unknown relay: {target}"
                    print(f"[ERROR] {error}")
                    if msg_id:
                        resp = create_command_response(msg_id, "error", error_details=error)
                        await websocket.send(json.dumps(resp, ensure_ascii=False))
                    continue

                if not isinstance(value, bool):
                    error = f"Value must be boolean for relay {target}"
                    print(f"[ERROR] {error}")
                    if msg_id:
                        resp = create_command_response(msg_id, "error", error_details=error)
                        await websocket.send(json.dumps(resp, ensure_ascii=False))
                    continue

                pin = relay_name_to_pin[target]

                # Инвертируем значение для PCF8575 (false -> True, true -> False)
                # Это соответствует оригинальному скрипту
                value_to_write = not value

                # Получаем текущее состояние порта
                current_state = list(pcf.port)

                # Сохраняем старое состояние для вывода
                old_state = current_state.copy()

                # Меняем нужный пин (реле)
                # Предполагаем, что пины реле находятся в старшем байте (8-15)
                # Пины сенсоров (0-7) не трогаем, оставляем как есть (или всегда 1)
                current_state[pin] = value_to_write

                # --- НОВАЯ ЛОГИКА: Устанавливаем биты сенсоров (0-7) в 1 ---
                # Даже если они были прочитаны как 0 при опросе, перед записью
                # мы принудительно устанавливаем их в 1.
                for sensor_pin_num in range(8): # Пины 0-7 для сенсоров
                    # Проверим, является ли пин сенсором, чтобы не перезаписать реле
                    # (это может быть избыточно, если реле всегда >= 8, но безопасно)
                    if sensor_pin_num in pin_to_sensor_name:
                        current_state[sensor_pin_num] = True
                    # Если пин 0-7 - это реле, он будет перезаписан ниже в цикле по реле
                    # или его не будет в range(8), если реле начинаются с 8+

                # --- КОНЕЦ НОВОЙ ЛОГИКИ ---

                # Преобразуем список битов в 16-битное значение
                low_byte = 0
                high_byte = 0
                for i in range(8):
                    if current_state[i]:  # pcf.port[i] for low byte (pins 0-7)
                        low_byte |= (1 << i)
                    if current_state[i + 8]:  # pcf.port[i+8] for high byte (pins 8-15)
                        high_byte |= (1 << i)

                # Теперь устанавливаем младший байт в 0xFF, как требовалось
                low_byte = 0xFF

                # Создаем 16-битное число: (старший_байт << 8) | младший_байт
                port_value_16bit = (high_byte << 8) | low_byte

                print(f"[I2C] Calculated 16-bit value to write to PCF8575: 0x{port_value_16bit:04X} (binary: {port_value_16bit:016b})")
                print(f"[I2C] Pin {pin} state changed from {old_state[pin]} to {current_state[pin]} (original command value was {value})")
                print(f"[I2C] Sensor pins (0-7) forced to 1 (0xFF low byte). Relay pins (8-15) updated based on commands.")

                # Записываем новое состояние в PCF8575
                pcf.port = current_state

                # Для ответа используем оригинальное значение команды
                current_state_by_name = {target: 1 if value else 0}

                if msg_id:
                    resp = create_command_response(msg_id, "success", current_state=current_state_by_name)
                    await websocket.send(json.dumps(resp, ensure_ascii=False))
                print(f"[INFO] Set {target} = {value} (internal PCF pin {pin} = {not value})")
                continue

            # === Обработка команд для LED-ленты ===
            if command_type in AVAILABLE_COMMANDS:
                target = cmd_payload.get("target", "strip1")
                if target not in ["strip1", "strip2"]:
                    if msg_id:
                        resp = create_command_response(msg_id, "error", error_details=f"Invalid target: {target}")
                        await websocket.send(json.dumps(resp, ensure_ascii=False))
                    continue

                thread = threading.Thread(target=execute_command, args=(target, command_type, cmd_payload))
                thread.start()
                continue

            # === Обработка нового формата light ===
            if "light" in cmd_payload and isinstance(cmd_payload["light"], dict):
                light_settings = cmd_payload["light"]
                target = light_settings.get("target", "strip1")
                if target not in ["strip1", "strip2"]:
                    print(f"[WARN] Неверная цель ленты: {target}")
                    continue

                brightness_pct = None
                color_tuple = None

                if "brightness" in light_settings:
                    try:
                        brightness_pct = int(light_settings["brightness"])
                        brightness_pct = max(0, min(100, brightness_pct))
                    except (ValueError, TypeError):
                        print(f"[WARN] Некорректное значение brightness: {light_settings['brightness']}")

                if "color" in light_settings:
                    color_name = light_settings["color"].lower()
                    if color_name in COLOR_MAP:
                        color_tuple = COLOR_MAP[color_name]
                    else:
                        print(f"[WARN] Неизвестный цвет: {color_name}")

                apply_light_settings(target, brightness_pct, color_tuple)
                continue

            # Неизвестная команда
            if msg_id:
                resp = create_command_response(msg_id, "invalid_command", error_details=f"Unknown command: {command_type}")
                await websocket.send(json.dumps(resp, ensure_ascii=False))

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
    global last_sensor_states
    print(f"Опрос PCF8575 каждые {POLL_INTERVAL} сек.")
    try:
        last_sensor_states = get_current_sensor_states()

        while True:
            if websocket is None:
                await asyncio.sleep(1)
                continue

            current_states = get_current_sensor_states()

            for name, current_val in current_states.items():
                prev_val = last_sensor_states.get(name)
                if prev_val != current_val:
                    event = create_sensor_event(name, current_val)
                    print(f"[EVENT] {event}")
                    await send_via_websocket(event)

            last_sensor_states = current_states
            await asyncio.sleep(POLL_INTERVAL)

    except asyncio.CancelledError:
        print("[INFO] poll_sensors_loop остановлен.")
    except Exception as e:
        print(f"[ERROR] poll_sensors_loop: {e}")

# === Функция для корректного завершения ===

def turn_off_all():
    global strips, pcf
    print("Выключение всех устройств...")

    if pcf is not None:
        try:
            current = list(pcf.port)
            for pin in relay_name_to_pin.values():
                current[pin] = True  # выключено (инверсия)
            pcf.port = current
            print("Все реле выключены.")
        except Exception as e:
            print(f"Ошибка при выключении реле: {e}")

    for strip in strips.values():
        try:
            clear(strip)
        except Exception as e:
            print(f"Ошибка при очистке ленты: {e}")
    print("Все LED-ленты очищены.")

def cleanup_and_exit(signum=None, frame=None):
    print("\nЗавершение работы...")
    turn_off_all()
    if websocket is not None:
        asyncio.create_task(websocket.close())
        print("WebSocket закрыт.")
    exit(0)

# === Основная программа ===

async def main():
    global strips, pcf

    # Инициализация лент
    for strip_name in ["strip1", "strip2"]:
        strip_config = CAPABILITIES.get(strip_name, {})
        if not strip_config:
            print(f"Предупреждение: {strip_name} не найден в конфигурации")
            continue

        length = strip_config.get("length", 30)
        pin = STRIP_PINS.get(strip_name)
        if pin is None:
            print(f"Ошибка: не указан пин для {strip_name}")
            continue

        # Канал: GPIO18 → 0, GPIO13 → 1
        channel = 0 if pin == 18 else 1

        strip = Adafruit_NeoPixel(
            length,
            pin,
            LED_FREQ_HZ,
            LED_DMA,
            LED_INVERT,
            LED_BRIGHTNESS,
            channel
        )
        strip.begin()
        strips[strip_name] = strip

        # Применяем начальные настройки
        apply_light_settings(strip_name)

    set_connection_status(False)
    build_device_mappings()

    try:
        pcf = PCF8575(I2C_PORT, PCF_ADDRESS)
        initial_state = [True] * 16
        pcf.port = initial_state
        print("PCF8575 инициализирован.")
    except Exception as e:
        print(f"Ошибка инициализации PCF8575: {e}")
        return

    signal.signal(signal.SIGINT, cleanup_and_exit)
    signal.signal(signal.SIGTERM, cleanup_and_exit)

    poll_task = asyncio.create_task(poll_sensors_loop())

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