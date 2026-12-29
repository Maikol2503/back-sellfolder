# SellFolder Backend — Arquitectura, Seguridad y Reglas (`AGENTS.md`)

Este documento es de lectura y cumplimiento obligatorio para cualquier agente antes de crear o modificar código en `back/`.

---

## 0. Memoria Viva y Continuidad entre Sesiones (`../CONTEXT.md`) — OBLIGATORIO

Para no perder el contexto al cambiar de chat o de agente:
1. **Antes de empezar cualquier tarea**: Lee obligatoriamente **`../CONTEXT.md`** (`/Users/maikol2503/sellfolder/CONTEXT.md`) para conocer el estado actual de infraestructura, integraciones y últimos cambios realizados en backend y frontend.
2. **Al finalizar cualquier cambio relevante**: Actualiza **`../CONTEXT.md`** registrando brevemente la fecha, el cambio realizado (rutas, modelos, migraciones, prompts o servicios) y las decisiones vigentes.

---

## 1. Stack, Configuración y Compatibilidad Python

- **Stack**: FastAPI + SQLAlchemy 2.0 (`Mapped`, `mapped_column`) + PyMySQL + Alembic + Pydantic v2 (`pydantic-settings`).
- **Compatibilidad obligatoria con Python 3.9+**: El entorno local (`.venv`) usa Python 3.9 mientras producción (Railway) usa Python 3.13. **Usar siempre `Optional[T]` / `Union[A, B]` de `typing`** en esquemas Pydantic, modelos y firmas evaluadas en runtime (no usar `str | None` sin `from __future__ import annotations`).
- **Singleton de configuración**: `app/core/config.py` expone `settings = Settings()`. Importar siempre `from app.core.config import settings` (no existe `get_settings()`).

---

## 2. Arquitectura por Capas (`app/`)

1. `api/routes/` y `api/deps.py`: Endpoints HTTP delgados, `AuthContext`, validación de permisos (`require_permission("can_view" | "can_create" | "can_edit" | "can_delete" | "can_take")`, `require_owner`) y `rate_limit(...)`.
2. `schemas/`: Contratos Pydantic v2 (`ConfigDict(from_attributes=True)`).
3. `services/`: Lógica de negocio (`auth_service`, `catalog_service`, `photo_service`, `ai_service`, `email_service`, `notification_service`, `storage_service`, `team_service`, `settings_service`, `audit_service`, `google_oauth_service`).
4. `repositories/`: Consultas SQLAlchemy aisladas por entidad.
5. `models/`: Modelos SQLAlchemy (`Base`, `TimestampMixin`). **Todo modelo nuevo debe exportarse en `app/models/__init__.py`**.

---

## 3. Reglas Críticas de Negocio y Seguridad

- **Aislamiento Multi-Tenant estricto**: Todo recurso pertenece a un `tenant_id`. Jamás consultar, modificar, borrar o servir archivos por `id` sin filtrar simultáneamente por `ctx.tenant.id`.
- **Limpieza de cuentas huérfanas**: Al eliminar el último espacio de trabajo de un usuario que no pertenece a ningún otro espacio activo, limpiar su registro huérfano para permitir re-registro limpio con el mismo email.
- **Base de datos y Alembic**: Producción corre sobre **TiDB Cloud (MySQL con TLS)**. Todo cambio de esquema debe incluir su migración en `alembic/versions/` verificando existencia con `sa.inspect(bind)` para ser idempotente.
- **Esquemas visuales de BD obligatorios (`../estructura de la base de datos/`)**:
  - Existen 6 diagramas oficiales en `/Users/maikol2503/sellfolder/estructura de la base de datos/`: `0_mapa_general_base_de_datos_sellfolder.png`, `1_esquema_identidad_multitienda_y_rbac.png`, `2_esquema_catalogo_atributos_ia_y_fotos_r2.png`, `3_esquema_ventas_maestros_y_empaquetado.png`, `4_esquema_notificaciones_push_y_auditoria.png` y `modelo_conceptual_sellfolder.png`.
  - **Obligatorio ante cualquier cambio de estructura en BD** (tablas, columnas, FKs, UKs, índices o relaciones): actualizar los PNG correspondientes (incluyendo el mapa general y el modelo conceptual si aplica) y **validar explícitamente** que coinciden con `Base.metadata.tables` e inspeccionar visualmente las imágenes generadas para garantizar que no haya solapamientos, cortes ni errores antes de cerrar la tarea.
- **Almacenamiento privado de fotos (`storage_service.py` + `image_security.py`)**: `local` en desarrollo y **Cloudflare R2 100% privado** en producción. Nunca exponer URLs públicas directas de R2; validar siempre prefijo `tenants/{tenant_id}/...` y sanear imágenes con `Pillow` (`JPG`, `PNG`, `WEBP`).
- **Autenticación y correo (`email_service.py`)**:
  - Registro en 3 pasos con `email_verifications` (datos + OTP -> validación OTP con `setup_token` -> nombre del espacio con reanudación automática si el usuario cierra antes de completarlo).
  - Envío de emails por **API HTTPS de Resend** (`RESEND_API_KEY`, puerto `443`) como vía principal para producción en Railway, con fallback automático a `SMTP_*` cuando `RESEND_API_KEY` no está definida.
- **IA Multimodal (`ai_service.py` + `ai_defaults.py`)**:
  - 1 sola llamada a Gemini por carpeta (usando collage numerado si hay varias fotos), soportando prompt del espacio o `DEFAULT_VINTED_AI_PROMPT`, variación anti-duplicados entre carpetas del mismo producto y `extra_instructions` opcionales al generar/regenerar.
  - En el bloque fijo por defecto: desperfectos entre paréntesis dentro de `Estado` (sin línea `Desperfectos`) y línea `Tejido` solo cuando se detecta composición/tejido o lo indica el usuario (sin inventar datos).
- **Notificaciones y Web Push (`notification_service.py`)**:
  - Snapshot persistente en `notifications` (`ondelete="SET NULL"` en `product_id` + `thumbnail_data_url`) + envío Web Push VAPID (`pywebpush`) a `push_subscriptions` limpiando suscripciones `404`/`410`.
- **Endurecimiento en producción**: Con `ENVIRONMENT="production"`, ocultar `/docs`, `/redoc` y `/openapi.json`, mantener cabeceras de seguridad y nunca filtrar trazas internas ni SQL en respuestas de error.

---

## 4. Terminología y Verificación

- **Terminología**: Usar siempre **Producto** (`product`) y **Carpeta** (`folder`).
- **Tests obligatorios**: Antes de cerrar cualquier cambio en `back/`, ejecutar `./.venv/bin/pytest -q` y verificar que toda la suite pasa. Si hubo cambios de estructura de BD, verificar también la actualización y validación visual de los esquemas en `../estructura de la base de datos/`.
