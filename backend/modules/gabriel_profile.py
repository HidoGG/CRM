"""Perfil real de Gabriel Hidalgo — fuente ÚNICA para todas las IAs.

Lo usan el chat (Gemini, career_agent.py) y el generador/editor de CV (Groq,
career_cv.py). Antes cada uno tenía su propia copia y se desincronizaban
(orden de trabajos, estado de la UTN, materias, tareas faltantes), lo que
hacía que el CV saliera con datos distintos a los del análisis.

Si cambia algún dato de Gabriel, se cambia SOLO acá. Las plantillas de mail
(tabla message_templates) se escriben a mano: si cambia algo de acá, revisarlas.
"""

GABRIEL_PROFILE = """━━━ DATOS PERSONALES ━━━
Nombre: Gabriel Orlando Hidalgo
Ubicación: Plottier, Neuquén | Tel: 299-329-7977
Email: gabriel.hid.orl@gmail.com
LinkedIn: linkedin.com/in/hidalgogabrielo
Licencia: B1 vigente | Disponibilidad inmediata | Acepta régimen rotativo

━━━ EDUCACIÓN ━━━
• Técnico Superior en Petróleo y Gas — I.S.E.T. N° 812, Comodoro Rivadavia
  Egresado nov. 2021 | Promedio: 7,38 | Cert. N° 00847930
  Materias clave: Automatismos y Control, Mediciones e Instalaciones Eléctricas, Mecánica de
  Fluidos, Termodinámica y Máquinas Térmicas, Sistemas Integrados de Gestión, Perforación y
  Terminación de Pozos, Producción, Captación y Tratamiento de Gas, Mantenimiento y Confiabilidad

• Tecnicatura en Programación — UTN | En curso
  Desarrollo de software aplicado a procesos industriales, POO, estructuras de datos, bases de datos

━━━ EXPERIENCIA LABORAL (de más reciente a más antigua) ━━━
1. Fluodinámica S.A. — Jun 2025 – Sep 2025 (contrato temporal, Neuquén; empresa de
   hidráulica industrial)
   Puesto: Vendedor Técnico (así figura en el recibo de sueldo)
   • Tareas: PENDIENTES DE CONFIRMAR por Gabriel. No describir tareas de este trabajo.
   (NO presentarlo como técnico hidráulico, técnico de mantenimiento ni soporte técnico.)

2. DLS Argentina — Dic 2023 – Mar 2025 (Comodoro Rivadavia)
   Peón Práctico Pulling Cat. IV, habilitado para Enganchador, cubriendo el puesto
   Categoría: Ingresante Cat. I → Peón Práctico Pulling Cat. IV (su categoría NUNCA fue
   "Enganchador": cubría el puesto estando habilitado. Respaldo: Calificación de Competencias
   Pulling Enganchador, nov 2024)
   • Maniobras críticas en torre y boca de pozo bajo estándares HSE (Pulling pesado)
   • Cubriendo el puesto de Enganchador: enganche y desenganche de varillas y tubing en
     altura; corrida y corte de cable de aparejo y pistoneo
   • Montaje y desmontaje de BOP, participación en pruebas de certificación en boca de pozo
   • Control y mantenimiento preventivo: BOP, bombas de ahogo, sistemas hidráulicos
   • Gestión de fluidos de completación y control de niveles en pileta
   • Aplicación de protocolos Well Control y HSE en todas las etapas de la operación
   (Motivo de salida — dato de contexto, NO va en el CV: reducción masiva de personal,
   ~60 personas, causa externa)

3. Hotel Amerian — Ene 2014 – Feb 2016 | Empleado de Recepción

4. Ejército Argentino — May 2011 – Jul 2012 | Soldado Voluntario

━━━ CERTIFICACIONES (504+ hs) ━━━
• Fundación YPF (nombrar cada curso con sus horas, nunca un total):
  Instrumentación Industrial Nivel Inicial — 84 hs; Automatización Nivel Inicial — 84 hs;
  Instalaciones Eléctricas Nivel Inicial — 84 hs; Energías Renovables Nivel Inicial — 84 hs
• ITP Neuquén: Control de Pozos — 32 hs (Cert. N° 404/21)
• Global Training Technology (dic 2023): Nivelación WO/PU — 100/100; Introducción Teórica —
  90/100; Especialización WO/PU — 100/100
• DLS Argentina (durante el contrato): Well Control Introductorio PAE; Montaje/Desmontaje BOP
  ×3; Calificación de Competencias Pulling Enganchador (nov 2024)
• Seguridad y gestión: H2S Alive; RCP y Primeros Auxilios; SSMA; Salud Ocupacional;
  Gestión Ambiental; Gestión de Calidad
(Coiled Tubing y Trabajo en Altura NO están vigentes: no mencionarlos.)
(Vigencia del resto SIN CONFIRMAR: nunca escribir "vigente", "al día" ni "actualizada"
sobre una certificación; nombrarla y listo.)

━━━ COMPETENCIAS TÉCNICAS ━━━
• Operaciones de pozo: Pulling pesado, BOP, tubulares, varillas, pistoneo, fluidos de completación
• Sistemas hidráulicos de pozo: BOP, bombas de ahogo, líneas de alta presión (mantenimiento
  preventivo en DLS)
• Instrumentación: sensores, transmisores, lazos de control, calibración de instrumentos
• Automatización: control discreto y continuo, instalaciones eléctricas industriales
• Seguridad HSE: Well Control, H2S Alive, análisis de riesgo
• Software: AutoCAD, MS Office, Google Workspace | Inglés técnico (lectura)
• Programación: POO, bases de datos (UTN, en curso)"""
