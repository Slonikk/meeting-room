#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import time
from pcf8575 import PCF8575

# --- Настройки ---
I2C_PORT = 1  # Обычно 1 на Raspberry Pi
PCF_ADDRESS = 0x20  # Адрес PCF8575 на шине I2C
RELAY_PINS = list(range(8, 16))  # Пины P08-P13 (внутренняя нумерация библиотеки pcf8575)
# Если нужно задействовать другие пины, измените этот список.
# Например, для всех пинов от P08 до P15: list(range(8, 16))
# Или конкретные пины: [8, 9, 10, 11, 12, 13]
DELAY = 1  # Задержка в секундах между включениями/выключениями

def main():
    try:
        # Инициализация PCF8575
        pcf = PCF8575(I2C_PORT, PCF_ADDRESS)
        print(f"Инициализирован PCF8575 по адресу 0x{PCF_ADDRESS:02X}")

        # Начальное состояние: все пины в True (для инвертированных реле - это "выключено")
        initial_state = [True] * 16  # 16 пинов (P00-P15)
        pcf.port = initial_state
        print("Все пины PCF8575 установлены в начальное состояние (True).")
        time.sleep(1) # Небольшая пауза перед началом

        # Включаем реле последовательно
        print("\n--- Включение реле ---")
        for pin in RELAY_PINS:
            print(f"Включаю реле на пине {pin}...")
            # Получаем текущее состояние всех пинов
            current_state = list(pcf.port)
            # Устанавливаем нужный пин в False (для инвертированных реле - это "включено")
            current_state[pin] = False
            # Применяем новое состояние
            pcf.port = current_state
            time.sleep(DELAY)

        # Выключаем реле последовательно
        print("\n--- Выключение реле ---")
        for pin in RELAY_PINS:
            print(f"Выключаю реле на пине {pin}...")
            # Получаем текущее состояние всех пинов
            current_state = list(pcf.port)
            # Устанавливаем нужный пин обратно в True (для инвертированных реле - это "выключено")
            current_state[pin] = True
            # Применяем новое состояние
            pcf.port = current_state
            time.sleep(DELAY)

        print("\n--- Тест завершен ---")
        # Опционально: выключить все реле в конце
        # pcf.port = initial_state
        # print("Все выбранные реле выключены.")

    except Exception as e:
        print(f"Произошла ошибка: {e}")

if __name__ == "__main__":
    main()