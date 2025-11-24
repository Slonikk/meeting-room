import websockets
import json
import time
import threading
from typing import Optional

# Глобальные переменные для управления состоянием
ws_app: Optional[websocket.WebSocketApp] = None
stop_ping_thread = threading.Event()
last_pong = time.time()  # время последнего pong
pong_received = True
pong_lock = threading.Lock()

def on_message(ws, message):
    global last_pong, pong_received
    try:
        data = json.loads(message)
        print("Получен JSON:")
        print(json.dumps(data, indent=4, ensure_ascii=False))

        # Проверяем, не является ли сообщение pong
        if isinstance(data, dict) and data.get("cmd") == "pong":
            with pong_lock:
                last_pong = time.time()
                pong_received = True
    except json.JSONDecodeError:
        print("Сообщение не является валидным JSON:")
        print(message)

def on_error(ws, error):
    print(f"Ошибка: {error}")

def on_close(ws, close_status_code, close_msg):
    print("Соединение закрыто")
    stop_ping_thread.set()  # Останавливаем пинг при закрытии

def on_open(ws):
    print("Подключено к веб-сокету")
    # Отправляем init при подключении
    try:
        ws.send(json.dumps({"cmd": "init"}))
        print('Отправлено: {"cmd": "init"}')
    except Exception as e:
        print(f"Не удалось отправить init: {e}")

    # Сбрасываем флаги и запускаем пинг в отдельном потоке
    stop_ping_thread.clear()
    thread = threading.Thread(target=ping_worker, args=(ws,), daemon=True)
    thread.start()

def ping_worker(ws):
    """Отправляет ping каждые 10 секунд и ждёт pong в течение 5 сек"""
    global pong_received

    while not stop_ping_thread.is_set():
        time.sleep(10)  # ждём 10 сек между пингами

        if stop_ping_thread.is_set():
            break

        # Отправляем ping
        try:
            with pong_lock:
                pong_received = False
            ws.send(json.dumps({"cmd": "ping"}))
            print('Отправлено: {"cmd": "ping"}')
        except Exception as e:
            print(f"Ошибка при отправке ping: {e}")
            reconnect()
            break

        # Ждём pong 5 секунд
        time.sleep(0.1)
        timeout = time.time() + 5
        pong_got = False

        while time.time() < timeout:
            if stop_ping_thread.is_set():
                return
            with pong_lock:
                if pong_received:
                    pong_got = True
                    break
            time.sleep(0.1)

        if not pong_got:
            print("❌ pong не получен за 5 секунд. Переподключение...")
            reconnect()
            break

def reconnect():
    """Закрывает текущее соединение и запускает переподключение"""
    global ws_app, stop_ping_thread
    stop_ping_thread.set()
    if ws_app:
        try:
            ws_app.close()
        except:
            pass

def connect_websocket():
    global ws_app
    ws_url = "ws://kabina.cariot.ru:8081?pc=1"
    
    ws_app = websocket.WebSocketApp(ws_url,
                                    on_open=on_open,
                                    on_message=on_message,
                                    on_error=on_error,
                                    on_close=on_close)
    
    ws_app.run_forever(ping_interval=30, ping_timeout=10)

def main():
    print("Запуск клиента с пингом и проверкой pong...")
    while True:
        try:
            connect_websocket()
        except Exception as e:
            print(f"Неожиданная ошибка: {e}")
        
        print("Переподключение через 3 секунды...")
        time.sleep(3)

if __name__ == "__main__":
    main()
