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

• Tecnicatura Universitaria en Programación — UTN | En curso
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
   • Mantenimiento preventivo de equipos de pozo
   • Gestión de fluidos de completación y control de niveles en pileta
   • Aplicación de protocolos Well Control y HSE en todas las etapas de la operación
   • Diagramas rotativos
   (NO hacía mantenimiento de bombas de ahogo ni hay respaldo de "sistemas hidráulicos de
   alta presión": no mencionarlos.)
   (Motivo de salida — dato de contexto, NO va en el CV: reducción masiva de personal,
   ~60 personas, causa externa)

3. Hotel Amerian — Ene 2014 – Feb 2016 | Empleado de Recepción

4. Ejército Argentino — May 2011 – Jul 2012 | Soldado Voluntario

━━━ CERTIFICACIONES Y CURSOS ━━━
Son cursos APROBADOS, sin vencimiento: nunca escribir "vigente", "al día", "renovada" ni
"actualizada". Nombrar cada curso con su institución, horas y año; nunca un total de horas.
• Formación técnica: Control de Pozos — ITP, 32 hs (2021) · Coiled Tubing — ITP, 32 hs (2021) ·
  Well Control Introductorio — PAE (2023) · Especialización Workover y Pulling — Global Training
  Technology (2023)
• Fundación YPF (2021, 84 hs c/u): Instrumentación Industrial · Automatización · Instalaciones
  Eléctricas · Energías Renovables
• Capacitaciones en DLS (2023–2025): Calificación de Competencias Pulling Enganchador (nov 2024) ·
  Montaje y desmontaje de BOP · Trabajo en Altura (última renovación feb 2025) · Ácido Sulfhídrico
  Básico (H2S) · RCP y Primeros Auxilios · SSMA, Medio Ambiente y Calidad
(El curso de H2S se llama "Ácido Sulfhídrico Básico (H2S)": NUNCA "H2S Alive".)

━━━ COMPETENCIAS TÉCNICAS ━━━
• Operaciones de pozo: Pulling pesado, BOP, tubulares, varillas, pistoneo, fluidos de completación
• Equipos de pozo: montaje y desmontaje de BOP, mantenimiento preventivo de equipos de pozo
• Instrumentación: sensores, transmisores, lazos de control, calibración de instrumentos
• Automatización: control discreto y continuo, instalaciones eléctricas industriales
• Seguridad HSE: Control de Pozos / Well Control, H2S, trabajo en altura, análisis de riesgo
• Software: AutoCAD, MS Office, Google Workspace | Inglés técnico (lectura)
• Programación: POO, bases de datos (UTN, en curso)"""
