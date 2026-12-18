Мини-агент для удалённого мониторинга компьютеров (этап 6 плана).

1. Зарегистрируйте агент на сервере ассистента и получите токен:
       python -m app.tools.agents register home-pc
   (или нажмите «+ Агент» на странице /dashboard веб-интерфейса).

2. На удалённом компьютере установите зависимости (httpx и psutil):
       pip install httpx psutil

3. Задайте переменные окружения и запустите:
       set ASSISTANT_URL=http://АДРЕС_СЕРВЕРА:8000/api/metrics
       set AGENT_TOKEN=agt_ваш_токен
       python agent/agent.py

Для одноразовой проверки отправки метрик:
       python agent/agent.py --once
