# macro-controles-gluco-v2
Nueva macro para controles de Glucovil

## Auditoría y métricas operativas

El menú principal incluye Centro de Auditoría, Dashboard Ejecutivo e Indicador de Ahorro Operacional.
Las ejecuciones de Control, Netting y Liberación se agregan en `data/auditoria_ejecuciones.csv`, dentro
de la carpeta de datos configurada para la aplicación. En instalaciones que comparten una carpeta de red,
el archivo centraliza las corridas realizadas desde ambas computadoras.

Antes de iniciar cada proceso se valida la existencia, tamaño, antigüedad y estructura mínima de los
archivos que consume esa etapa. Los errores críticos bloquean la ejecución; los archivos con más de
24 horas se muestran como advertencias.

Los tiempos manuales del indicador de ahorro se pueden editar desde la pantalla y se guardan en
`data/config_ahorro_operacional.json`. Los gráficos se dibujan con Matplotlib integrado en Tkinter;
la dependencia está declarada en `requirements.txt` y en la especificación de PyInstaller.
