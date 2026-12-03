# Guía: configurar la PC del local con Google Drive

Esta guía es para la computadora Windows del mostrador. Se hace **una sola vez**. Después de esto, el sistema guarda solo los Excel (catálogo y control de caja) y Google Drive los sube a la nube.

---

## 1. Instalar Google Drive para ordenadores

1. Entrá a <https://www.google.com/drive/download/> y descargá **Drive para ordenadores** (Google Drive for desktop).
2. Abrí el instalador (`GoogleDriveSetup.exe`) y seguí los pasos hasta terminar.
3. Cuando te lo pida, **iniciá sesión** con la cuenta de Google del kiosco (la misma donde querés guardar los respaldos).
4. Hacé clic en el ícono de Google Drive de la barra de tareas (al lado del reloj; si no lo ves, tocá la flechita `^`).
5. Tocá el engranaje ⚙ → **Preferencias**.
6. En la configuración (engranaje de la ventana de preferencias), activá la opción de **abrir Google Drive al iniciar el sistema** (el texto puede variar un poco según la versión). Así, cuando se prenda la PC del local, Drive arranca solo y sincroniza.

> Tip: dejá siempre la sesión de Drive iniciada en esta PC. Si Drive se desconecta, los archivos se siguen guardando en la PC, pero no suben hasta que vuelvas a iniciar sesión.

---

## 2. Crear la carpeta `Kiosco` en `Mi unidad`

1. Abrí el **Explorador de archivos** de Windows.
2. En el panel izquierdo, buscá la unidad **Google Drive** (suele llamarse `G:`, pero puede ser otra letra: `H:`, `I:`, etc.).
3. **Fijate bien qué letra tiene en tu PC**, la vas a necesitar en el paso 3.
4. Entrá a `Mi unidad`, hacé clic derecho → **Nuevo** → **Carpeta** y llamala exactamente `Kiosco`.
5. La ruta completa debería quedar así (cambiá la letra si la tuya es distinta):

   ```
   G:\Mi unidad\Kiosco
   ```

6. *(Recomendado)* Clic derecho sobre la carpeta `Kiosco` → **Acceso sin conexión** → **Disponible sin conexión**, para que los archivos queden guardados también en la PC.

---

## 3. Configurar el archivo `.env` en la PC del local

El archivo `.env` guarda la configuración propia de cada computadora. **No se sube a GitLab** (está ignorado en el repositorio), así que se configura **una sola vez** en esta PC y no se pisa cuando actualizás el sistema.

1. Abrí la carpeta del proyecto (la que tiene `manage.py`).
2. Si todavía no existe `.env`, copiá el archivo `.env.example` y renombrá la copia a `.env`.
3. Abrilo con el Bloc de notas y completá estas líneas (ajustá la letra de unidad si no es `G:`):

   ```
   RUTA_EXCEL_CATALOGO=G:\Mi unidad\Kiosco\Catalogo_Kiosco.xlsx
   RUTA_EXCEL_CAJA=G:\Mi unidad\Kiosco\Control_Caja.xlsx
   SUCURSAL_NOMBRE=El Garage
   ```

   - `RUTA_EXCEL_CATALOGO`: el sistema arma a partir de este nombre **tres respaldos rotativos** en la misma carpeta (`Catalogo_Kiosco_1.xlsx`, `Catalogo_Kiosco_2.xlsx` y `Catalogo_Kiosco_3.xlsx`). No hace falta cambiar nada en el `.env` para esto.
   - `RUTA_EXCEL_CAJA`: el Excel de Control de Caja, con una pestaña por turno.
   - `SUCURSAL_NOMBRE`: el nombre de tu local, que aparece en el Excel del catálogo.

4. Guardá el archivo y **reiniciá el sistema** (cerrá y volvé a abrir el servidor del kiosco) para que tome los cambios.

> Si dejás alguna ruta vacía, el Excel automático correspondiente simplemente no se genera.

---

## 4. Actualizar el sistema y verificar los archivos

### Actualizar

1. Cerrá el sistema del kiosco si está abierto.
2. Hacé doble clic en **`Actualizar_Kiosco.bat`** (está en la carpeta del proyecto) y esperá a que termine.
3. Volvé a abrir el sistema.

### Verificar que los Excel se generan y sincronizan

1. En el sistema, hacé una venta de prueba o editá un producto.
2. Esperá unos segundos y abrí `G:\Mi unidad\Kiosco` en el Explorador.
3. Tendrías que ver:
   - `Catalogo_Kiosco_1.xlsx`, `Catalogo_Kiosco_2.xlsx` y `Catalogo_Kiosco_3.xlsx`. Al principio van apareciendo de a uno (primero el 1, después el 2 y después el 3). Cuando están los tres, el sistema siempre pisa el **más viejo**, así que siempre quedan los 3 respaldos más recientes. Para saber cuál es el último, mirá la **Fecha de modificación** o la pestaña **Información** del archivo (`Generado el`).
   - `Control_Caja.xlsx`, con una pestaña por turno (por ejemplo `03-12-26 M`).
4. Fijate en el ícono de cada archivo: un **tilde verde** significa que ya se subió a Google Drive; las **flechas azules** significan que se está sincronizando.
5. Como prueba final, entrá a <https://drive.google.com> desde cualquier otro dispositivo y confirmá que la carpeta `Kiosco` tiene los archivos.

### Descargar el Excel de un turno a mano

En la sección **Caja** hay un botón **Exportar Excel**: en el turno abierto (junto a *Cerrar turno*) y en cada fila de *Turnos anteriores*. Descarga un archivo `Control_Caja_<día-mes-año>_<M|T|N>.xlsx` con las ventas de ese turno.

---

## 5. Problemas frecuentes

### Se cortó internet

No pasa nada: el sistema sigue guardando los Excel **en la PC** (en la carpeta de Google Drive). Cuando vuelva internet, Google Drive **sube solo** los cambios pendientes. No tenés que hacer nada. Las ventas y el stock no dependen de internet.

### Windows bloquea el archivo porque está abierto en Excel

Si tenés un Excel abierto (por ejemplo `Control_Caja.xlsx` o uno de los `Catalogo_Kiosco_*.xlsx`), Windows no deja que el sistema lo reemplace. Esto es lo que pasa:

- **Catálogo:** el sistema prueba automáticamente con el siguiente respaldo más viejo, así que normalmente no se pierde ningún guardado.
- **Control de caja:** el archivo no se actualiza hasta que lo cierres. Al **cerrar un turno**, el sistema te avisa en pantalla que no pudo guardar el Excel.

Qué hacer:

1. **Cerrá el archivo en Excel** (cerrá la ventana completa de ese libro).
2. Volvé al sistema y hacé cualquier cambio (una venta, una edición), o usá el botón **Exportar Excel** del turno para bajar la planilla completa al momento.
3. Al guardarse de nuevo, el sistema reconstruye toda la pestaña del turno desde la base de datos, así que **no se pierde ninguna venta**.

> Recomendación: para mirar los Excel, abrilos desde otro dispositivo (Drive en el celular o en otra PC) o hacé una copia en el escritorio. Así nunca bloqueás el archivo que usa el sistema.
