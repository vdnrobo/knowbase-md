"""Read-only data loading and page markup for the BOOBA motor experiment."""

import csv
import json
import math
from pathlib import Path

ROUTE = "/research/motor-pwm"
TITLE = "ШИМ и скорость двигателей БУБА"
CSV_NAME = "motor_inv_high_sweep.csv"
README_NAME = "motor_inv_high_sweep_README.txt"
FIELDS = ("mode", "wheel", "freq_hz", "cmd", "pwm_duty", "duration_ms", "ticks", "ticks_per_sec")
COLORS = ("#3b82f6", "#c07814", "#0c9989", "#be4db9", "#e45748", "#7a69d1")


def load_data(articles_dir):
    path = Path(articles_dir) / "02-BOOBA" / "files" / CSV_NAME
    groups, keys, rows = {}, set(), []
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not reader.fieldnames or not set(FIELDS).issubset(reader.fieldnames):
            raise ValueError("CSV columns are missing")
        for number, raw in enumerate(reader, 2):
            try:
                row = {field: int(raw[field]) for field in FIELDS[2:-1]}
                row.update(mode=raw["mode"], wheel=raw["wheel"], ticks_per_sec=float(raw["ticks_per_sec"]))
                if row["mode"] not in ("FWD", "INV_HIGH") or row["wheel"] not in ("L", "R"):
                    raise ValueError("unknown mode or wheel")
                if not (0 <= row["pwm_duty"] <= 255 and -255 <= row["cmd"] <= 255):
                    raise ValueError("PWM out of range")
                if row["freq_hz"] <= 0 or row["duration_ms"] <= 0:
                    raise ValueError("non-positive frequency or duration")
                speed = row["ticks_per_sec"]
                if not math.isfinite(speed) or not math.isclose(speed, row["ticks"] * 1000 / row["duration_ms"], abs_tol=.011, rel_tol=1e-6):
                    raise ValueError("invalid encoder rate")
                key = row["mode"], row["wheel"], row["freq_hz"], row["pwm_duty"]
                if key in keys:
                    raise ValueError("duplicate measurement")
                keys.add(key)
                row["effective_pwm"] = 255 - row["pwm_duty"] if row["mode"] == "INV_HIGH" else row["pwm_duty"]
                row["unexpected_sign"] = (row["mode"] == "FWD" and speed < 0) or (row["mode"] == "INV_HIGH" and speed > 0)
                series_id = f'{row["mode"]}:{row["wheel"]}:{row["freq_hz"]}'
                series = groups.setdefault(series_id, {"id": series_id, "mode": row["mode"], "wheel": row["wheel"], "frequency": row["freq_hz"], "points": []})
                series["points"].append(row)
                rows.append(row)
            except (ValueError, TypeError, KeyError, OverflowError) as error:
                raise ValueError(f"Invalid CSV row {number}: {error}") from error
    if not rows:
        raise ValueError("CSV has no measurements")
    series = sorted(groups.values(), key=lambda s: (s["mode"], s["frequency"], s["wheel"]))
    for group in series:
        group["points"].sort(key=lambda row: row["effective_pwm"])
    return {
        "series": series,
        "frequencies": sorted({r["freq_hz"] for r in rows}),
        "durations": sorted({r["duration_ms"] for r in rows}),
        "count": len(rows),
        "speed_max": max(100, math.ceil(max(abs(r["ticks_per_sec"]) for r in rows) / 100) * 100),
        "unexpected_signs": sum(r["unexpected_sign"] for r in rows),
    }


def json_script(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c").replace("&", "\\u0026")


def render(data):
    frequencies = "".join(
        f'<label class="research-frequency" style="--series-color:{COLORS[i % len(COLORS)]}">'
        f'<input type="checkbox" data-frequency="{frequency}" checked>'
        f'<span class="research-swatch"></span>{frequency} Гц</label>'
        for i, frequency in enumerate(data["frequencies"])
    )
    durations = ", ".join(str(value) for value in data["durations"])
    return f'''
    <p class="research-category"><a href="/categories/02-BOOBA">БУБА</a> / Исследование двигателей</p>
    <p class="research-intro">Измеренные показания энкодеров при разных значениях и частотах ШИМ. Скорость выражена в тиках в секунду.</p>
    <p class="research-meta">{data['count']} измерений <span>·</span> {len(data['series'])} кривые <span>·</span> {durations} мс на замер</p>
    <section class="research-workspace" data-motor-research aria-label="Графики исследования">
      <div class="research-toolbar" hidden data-research-controls>
        <div class="research-segment" role="group" aria-label="Представление">
          <button type="button" data-view="3d" aria-pressed="true">3D</button>
          <button type="button" data-view="2d" aria-pressed="false">2D</button>
        </div>
        <div class="research-segment" role="group" aria-label="Отображение скорости">
          <button type="button" data-speed="absolute" aria-pressed="true">Модуль скорости</button>
          <button type="button" data-speed="signed" aria-pressed="false">Со знаком</button>
        </div>
        <button class="reader-icon-button" type="button" data-camera-reset title="Сбросить положение камеры" aria-label="Сбросить положение камеры"><img class="ui-icon" src="/static/icons/rotate-ccw.svg" alt=""></button>
        <button class="research-export" type="button" data-export-png hidden><img class="ui-icon" src="/static/icons/download.svg" alt="">Скачать PNG</button>
      </div>
      <div class="research-filters" data-3d-only hidden>
        <div class="research-segment" role="group" aria-label="Режим двигателя">
          <button type="button" data-mode="FWD" aria-pressed="true">Прямой ШИМ</button>
          <button type="button" data-mode="INV_HIGH" aria-pressed="false">Обратный ШИМ</button>
          <button type="button" data-mode="both" aria-pressed="false">Оба режима</button>
        </div>
        <fieldset class="research-wheels"><legend>Колёса</legend>
          <label><input type="checkbox" data-wheel="L" checked><span class="research-line-key"></span>L</label>
          <label><input type="checkbox" data-wheel="R" checked><span class="research-line-key is-dashed"></span>R</label>
        </fieldset>
        <fieldset class="research-frequencies"><legend>Частота</legend>{frequencies}</fieldset>
      </div>
      <div class="research-selection" hidden data-research-controls>
        <label for="research-series" data-series-label>Выбрать кривую</label>
        <select id="research-series" data-series-select></select>
        <span class="research-status" role="status" aria-live="polite" data-research-status></span>
      </div>
      <div class="research-comparison" data-comparison hidden></div>
      <p class="research-fallback" data-research-fallback hidden role="status"></p>
      <div class="research-axis-captions" data-3d-only hidden><span><b>X</b> · ШИМ</span><span><b>Y</b> · Частота, Гц (log)</span><span><b>Z</b> · Скорость, тики/с</span></div>
      <div class="research-chart" data-chart-stage hidden>
        <div class="research-three" data-three-stage role="img" tabindex="0" aria-label="3D: скорость, ШИМ и логарифмическая частота"></div>
        <div class="research-flat" data-flat-stage hidden><canvas data-flat-canvas role="img" aria-label="Скорость в зависимости от ШИМ"></canvas></div>
        <div class="research-tooltip" data-chart-tooltip hidden></div>
        <p class="research-empty" data-chart-empty hidden role="status">Нет выбранных кривых.</p>
      </div>
      <details class="research-table" data-research-table hidden>
        <summary>Измерения выбранных кривых: тики/с с исходным знаком</summary>
        <div class="research-table-scroll"><table><thead></thead><tbody></tbody></table></div>
      </details>
      <noscript><style>[data-script-pending] {{ display:none; }}</style><p>Интерактивные графики доступны с JavaScript. Исходные измерения можно скачать ниже.</p></noscript>
      <p data-script-pending>Графики загружаются. Исходный CSV доступен для скачивания ниже.</p>
    </section>
    <section class="research-notes">
      <h2>Что измерялось</h2>
      <p>Прогон выполнен на роботе БУБА: отдельно для левого и правого колеса, двух режимов управления и частот 100, 250, 500, 1000, 2000 и 5000 Гц. В исходном наборе каждый замер длится 1000 мс, поэтому число тиков за замер численно совпадает с тиками в секунду.</p>
      <p><strong>Прямой ШИМ:</strong> один вход драйвера равен 0, на второй подаётся ШИМ. <strong>Обратный ШИМ:</strong> один вход постоянно равен 1, на второй подаётся ШИМ. Для сравнения режимов по оси ШИМ откладывается эффективное значение: <code>pwm_duty</code> для прямого и <code>255 − pwm_duty</code> для обратного. Эта шкала используется на графиках и в таблице; исходное значение доступно в подсказке точки. CSV сохраняется без изменений.</p>
      <h2>Что видно в этом прогоне</h2>
      <p>Для прямого ШИМ характер зависимости на малых значениях ШИМ меняется с частотой; показания двух колёс различаются. При обратном ШИМ модуль скорости растёт с увеличением эффективного ШИМ <code>255 − pwm_duty</code>, а кривые разных частот расположены близко друг к другу. Преобразование горизонтальной оси не меняет измеренные скорости и не подгоняет точки под прямую.</p>
      <p class="research-observation">В исходном файле есть {data['unexpected_signs']} измерения с неожиданным знаком: при прямом ШИМ у правого колеса на 100 Гц при ШИМ 10 и 20 записаны −57 и −100 тиков/с. Они сохранены, отмечены на графиках и не объявляются ошибками без дополнительной проверки.</p>
      <h2>Ограничения исследования</h2>
      <p>На каждое сочетание параметров приходится один замер. Доверительные интервалы и повторяемость по этим данным не определяются. Нулевые и единичные отсчёты не задают достоверный порог трогания. Линии соединяют измеренные точки без сглаживания и не описывают поверхность между частотами.</p>
      <p>Точное питание, нагрузка, модель драйвера и разрешение энкодеров в файле не указаны. Поэтому здесь нет пересчёта в обороты в минуту и утверждения об оптимальной частоте для других условий.</p>
      <div class="research-downloads">
        <a class="download-button" href="/02-BOOBA/files/{CSV_NAME}" download><img class="ui-icon" src="/static/icons/download.svg" alt="">Исходный CSV</a>
        <a class="download-button" href="/02-BOOBA/files/{README_NAME}" download><img class="ui-icon" src="/static/icons/download.svg" alt="">Описание файла</a>
      </div>
    </section>
    <script type="application/json" id="motor-research-data">{json_script(data)}</script>
    <script type="importmap">{{"imports":{{"three":"/static/vendor/research/three/three.module.js"}}}}</script>
    <script type="module" src="/static/motor-research.js"></script>
    '''
