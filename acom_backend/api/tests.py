from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse
from rest_framework.test import APITestCase

from acom.domain.estados import EstadoInscripcion
from acom.models import ActividadComplementaria, CategoriaActividad
from acom.services import inscripciones

User = get_user_model()


class ApiAcomTestCase(APITestCase):
    """Flujo completo de la API: autenticación JWT + inscripción → evaluación →
    constancia → validación, cada paso autenticado como el rol que le corresponde."""

    def setUp(self):
        self.estudiante = User.objects.create_user("estudiante1", password="clave-segura-1")
        self.responsable = User.objects.create_user("docente1", password="clave-segura-1")
        self.depto = User.objects.create_user("depto1", password="clave-segura-1")
        self.depto.user_permissions.add(Permission.objects.get(codename="can_validate_credits"))
        self.actividad = ActividadComplementaria.objects.create(
            nombre="Verano de Investigación",
            categoria=CategoriaActividad.INVESTIGACION,
            responsable=self.responsable,
            creditos_valor=Decimal("2.00"),
        )

    def autenticar_con_jwt(self, username, password="clave-segura-1"):
        """Verifica el endpoint real de login JWT y deja el token listo para lo siguiente."""
        respuesta = self.client.post(
            reverse("api:token_obtain"),
            {"username": username, "password": password},
        )
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        self.assertIn("access", respuesta.data)
        token = respuesta.data["access"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return token

    def test_endpoint_sin_autenticar_devuelve_401(self):
        respuesta = self.client.get(reverse("api:actividades"))
        self.assertEqual(respuesta.status_code, 401)

    def test_login_jwt_y_listar_actividades(self):
        self.autenticar_con_jwt("estudiante1")
        respuesta = self.client.get(reverse("api:actividades"))
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(len(respuesta.data), 1)
        self.assertEqual(respuesta.data[0]["nombre"], "Verano de Investigación")

    def test_flujo_completo_inscripcion_hasta_creditos_validados(self):
        # 1. El estudiante se inscribe
        self.autenticar_con_jwt("estudiante1")
        respuesta = self.client.post(
            reverse(
                "api:inscribirse",
                kwargs={"actividad_id": self.actividad.id},
            )
        )
        self.assertEqual(respuesta.status_code, 201, respuesta.data)
        inscripcion_id = respuesta.data["id"]
        self.assertEqual(respuesta.data["estado"], EstadoInscripcion.INSCRITO)

        # inscribirse dos veces debe fallar con 400 (InscripcionDuplicadaError)
        respuesta_dup = self.client.post(
            reverse(
                "api:inscribirse",
                kwargs={"actividad_id": self.actividad.id},
            )
        )
        self.assertEqual(respuesta_dup.status_code, 400)

        # el resumen de créditos debe reflejar 0 mientras no se valide nada
        respuesta_resumen = self.client.get(reverse("api:resumen_creditos"))
        self.assertEqual(Decimal(respuesta_resumen.data["creditos_totales"]), Decimal("0.00"))
        self.assertFalse(respuesta_resumen.data["liberado"])
        self.assertEqual(len(respuesta_resumen.data["por_campo"]), len(CategoriaActividad.choices))

        # 2. El responsable evalúa (aprueba)
        self.autenticar_con_jwt("docente1")
        respuesta = self.client.post(
            reverse(
                "api:evaluar_inscripcion",
                kwargs={"inscripcion_id": inscripcion_id},
            ),
            {"aprobado": True, "observaciones": "Excelente desempeño"},
        )
        self.assertEqual(respuesta.status_code, 200, respuesta.data)
        self.assertEqual(respuesta.data["estado"], EstadoInscripcion.EVALUADO_APROBADO)

        # 3. El responsable emite la constancia
        respuesta = self.client.post(
            reverse(
                "api:emitir_constancia",
                kwargs={"inscripcion_id": inscripcion_id},
            )
        )
        self.assertEqual(respuesta.status_code, 201, respuesta.data)
        self.assertTrue(respuesta.data["folio"].startswith("ACOM-"))

        # un estudiante intentando emitir la constancia debe recibir 403 (no es el responsable)
        self.autenticar_con_jwt("estudiante1")
        respuesta_prohibida = self.client.post(
            reverse(
                "api:emitir_constancia",
                kwargs={"inscripcion_id": inscripcion_id},
            )
        )
        self.assertEqual(respuesta_prohibida.status_code, 403)

        # 4. Departamento valida y registra los créditos
        self.autenticar_con_jwt("depto1")
        respuesta = self.client.post(
            reverse(
                "api:validar_creditos",
                kwargs={"inscripcion_id": inscripcion_id},
            )
        )
        self.assertEqual(respuesta.status_code, 201, respuesta.data)
        self.assertEqual(Decimal(respuesta.data["creditos_otorgados"]), Decimal("2.00"))

        # un usuario sin el permiso de departamento recibe 403, no 500
        self.autenticar_con_jwt("estudiante1")
        respuesta_sin_permiso = self.client.post(
            reverse(
                "api:validar_creditos",
                kwargs={"inscripcion_id": inscripcion_id},
            )
        )
        self.assertEqual(respuesta_sin_permiso.status_code, 403)

        # 5. El resumen de créditos del estudiante ya refleja los 2.00 otorgados
        self.autenticar_con_jwt("estudiante1")
        respuesta_resumen = self.client.get(reverse("api:resumen_creditos"))
        self.assertEqual(Decimal(respuesta_resumen.data["creditos_totales"]), Decimal("2.00"))
        self.assertEqual(Decimal(respuesta_resumen.data["creditos_faltantes"]), Decimal("3.00"))
        self.assertEqual(
            Decimal(respuesta_resumen.data["por_campo"][CategoriaActividad.INVESTIGACION]),
            Decimal("2.00"),
        )


class ApiKardexYLiberablesTestCase(APITestCase):
    """Pruebas de API con JWT para el kárdex por campo y listado de liberables (E7)."""

    def setUp(self):
        self.estudiante = User.objects.create_user("estudiante_lib", password="clave-segura-1")
        self.responsable = User.objects.create_user("docente_lib", password="clave-segura-1")
        self.depto = User.objects.create_user("depto_lib", password="clave-segura-1")
        self.depto.user_permissions.add(Permission.objects.get(codename="can_validate_credits"))

    def autenticar_con_jwt(self, username, password="clave-segura-1"):
        respuesta = self.client.post(
            reverse("api:token_obtain"),
            {"username": username, "password": password},
        )
        self.assertEqual(respuesta.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {respuesta.data['access']}")

    def _acreditar(self, estudiante, categoria, creditos="1.00"):
        act = ActividadComplementaria.objects.create(
            nombre=f"Actividad {categoria}",
            categoria=categoria,
            responsable=self.responsable,
            creditos_valor=Decimal(creditos),
        )
        insc = inscripciones.inscribir(estudiante, act)
        inscripciones.evaluar(insc.id, self.responsable, aprobado=True)
        inscripciones.emitir_constancia(insc.id, self.responsable)
        inscripciones.validar_y_registrar(insc.id, self.depto)

    def test_estudiante_no_puede_consultar_liberables(self):
        self.autenticar_con_jwt("estudiante_lib")
        respuesta = self.client.get(reverse("api:liberables"))
        self.assertEqual(respuesta.status_code, 403)

    def test_resumen_y_liberables_con_cinco_creditos_validos(self):
        categorias = [codigo for codigo, _ in CategoriaActividad.choices[:5]]
        for cat in categorias:
            self._acreditar(self.estudiante, cat, "1.00")

        self.autenticar_con_jwt("estudiante_lib")
        resumen = self.client.get(reverse("api:resumen_creditos"))
        self.assertEqual(resumen.status_code, 200)
        self.assertEqual(Decimal(resumen.data["creditos_totales"]), Decimal("5.00"))
        self.assertEqual(Decimal(resumen.data["creditos_faltantes"]), Decimal("0.00"))
        self.assertTrue(resumen.data["liberado"])
        self.assertEqual(len(resumen.data["por_campo"]), len(CategoriaActividad.choices))

        self.autenticar_con_jwt("depto_lib")
        liberables = self.client.get(reverse("api:liberables"))
        self.assertEqual(liberables.status_code, 200)
        usernames = [est["username"] for est in liberables.data["estudiantes"]]
        self.assertEqual(usernames, ["estudiante_lib"])


class ApiSchemaTestCase(APITestCase):
    """Confirma que el esquema OpenAPI y las páginas de documentación responden 200."""

    def test_schema_openapi_disponible(self):
        respuesta = self.client.get("/api/schema/")
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn(b"openapi", respuesta.content)

    def test_swagger_ui_disponible(self):
        respuesta = self.client.get("/api/docs/")
        self.assertEqual(respuesta.status_code, 200)

    def test_redoc_disponible(self):
        respuesta = self.client.get("/api/redoc/")
        self.assertEqual(respuesta.status_code, 200)
