# Фичи

Одна фича = каталог `docs/features/<slug>/` (slug латиницей через дефис):

```text
docs/features/<slug>/
  spec.md        спецификация по шаблону docs/process/templates/feature.md
  design/        макеты и скриншоты (NN-что-на-экране.png) и design.md с описанием словами
```

Фичу создаёт и ведёт ИИ вместе с участником в режиме моделирования ([конвейер](../process/pipeline.md)). Готова к разработке, когда `status: ready` и `python3 tools/check full` зелёный.
