package dev.openan.workflow.engine.examples.workbench;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.openan.workflow.engine.model.Workflow;
import dev.openan.workflow.engine.registry.CenterExecutionReporting;
import dev.openan.workflow.engine.registry.HttpAuthProvider;
import dev.openan.workflow.engine.registry.LoadPsop;
import dev.openan.workflow.engine.registry.TlsPolicy;
import dev.openan.workflow.engine.runner.ExecutionReporter.DeliveryStatus;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class WorkbenchCenterCompatibilityTest {
  private static final String OC = "/rest/v1/orchestrate";
  private static final String START = "FIT workbench rank selection";
  private static final String FOREIGN_ONLY = "FIT workbench foreign candidate";
  private static final String HOST = "fit-workbench-host";
  private static final String FOREIGN = "fit-other-host";
  private static final ObjectMapper JSON = new ObjectMapper();
  private final HttpClient http = HttpClient.newHttpClient();
  @TempDir Path scratch;

  @Test
  @DisplayName("DFX-workflow-engine-sdk-compatibility-002")
  @Tag("feature:workflow-engine-sdk-java")
  @Tag("environment:with-workload-cluster")
  @Tag("components:orchestration-center")
  @Tag("priority:P1")
  @Tag("execution:full")
  @Tag("milestone:26-winter")
  void should_choose_and_run_the_declared_host_workflow() throws Exception {
    assumeTrue("1".equals(System.getenv("E2E_DFX_WORKBENCH")), "Requires the deterministic Center ranking profile");
    String base = System.getenv("ORCHESTRATION_CENTER_URL");
    String token = System.getenv("E2E_JAVA_OC_TOKEN");
    assertNotNull(base);
    assertNotNull(token);
    var workflowIds = new ArrayList<String>();
    var executionId = new AtomicReference<String>();
    var auth = HttpAuthProvider.bearer(token);
    var tls = TlsPolicy.strict();
    try (var reporting = new CenterExecutionReporting(base, auth, tls, scratch.resolve("reporting"))) {
      String foreign = publish(base, token, workflowIds, "FIT Workbench Foreign", FOREIGN, true);
      String generic = publish(base, token, workflowIds, "FIT Workbench Generic", null, false);
      String own = publish(base, token, workflowIds, "FIT Workbench Local", HOST, true);
      String legacy = publish(base, token, workflowIds, "FIT Workbench Legacy", HOST, false);
      var loadedLegacy = LoadPsop.loadForExecution(base, legacy, auth, tls);
      assertEquals(HOST, loadedLegacy.workflow().declaredHost().orElseThrow());
      assertTrue(LoadPsop.loadForExecution(base, generic, auth, tls).workflow().declaredHost().isEmpty());
      Workflow ambiguous = Workflow.fromMap(Map.of("name", "ambiguous", "steps", List.of(
          step("first", HOST, true, "second"), step("second", FOREIGN, true, "endNode"))));
      assertThrows(IllegalArgumentException.class, ambiguous::declaredHost);

      assertEquals(List.of(foreign, generic, own),
          LoadPsop.search(base, START, 10, auth, tls).stream().map(item -> item.getWorkflowId()).toList());
      Path provider = scratch.resolve("a2at.env");
      Files.writeString(provider, """
          A2AT_LLM_PROVIDER=openai
          A2AT_LLM_MODEL=fit-local
          A2AT_LLM_BASE_URL=http://127.0.0.1:1
          A2AT_LLM_DISABLE_SYSTEM_PROXY=true
          """ + "A2AT_LLM_API_KEY=" + UUID.randomUUID() + "\n");
      var workbench = new WorkbenchOrchestrator(base, null, true, provider.toString(), null, null,
          new WorkbenchOrchestrator.CenterAccess(auth, tls, false, Set.of(HOST)), reporting);
      var resolved = workbench.resolveWorkflow(START);
      assertEquals(own, resolved.psopId());
      assertEquals(HOST, resolved.workflow().declaredHost().orElseThrow());
      String modelProperty = "a2at.samples.llm.enabled";
      String previous = System.setProperty(modelProperty, "false");
      String reply;
      try {
        reply = workbench.run(START, false, new ExecutionCancellation(), executionId::set);
      } finally {
        if (previous == null) {
          System.clearProperty(modelProperty);
        } else {
          System.setProperty(modelProperty, previous);
        }
      }
      assertTrue(!reply.isBlank());
      assertNotNull(executionId.get());
      var reporter = reporting.forPsop(resolved.loaded());
      assertNotNull(reporter);
      assertEquals(DeliveryStatus.ACKNOWLEDGED, reporter.awaitDelivery(executionId.get(), Duration.ofSeconds(20)));
      var record = request(base, token, "GET", OC + "/execution-records/" + executionId.get(), null, 200).path("data");
      assertEquals(own, record.path("psop_id").asText());
      assertEquals("success", record.path("status").asText());
      var unavailable = assertThrows(IllegalStateException.class, () -> workbench.resolveWorkflow(FOREIGN_ONLY));
      assertTrue(unavailable.getMessage().contains(foreign) && unavailable.getMessage().contains(FOREIGN));
    } finally {
      if (executionId.get() != null) {
        request(base, token, "DELETE", OC + "/execution-records/" + executionId.get(), null, 200);
      }
      for (String id : workflowIds) {
        request(base, token, "DELETE", OC + "/workflows/" + id, null, 200);
      }
    }
  }

  private String publish(String base, String token, List<String> ids, String name, String host, boolean explicit)
      throws Exception {
    String id = "fit-workbench-" + UUID.randomUUID();
    var workflow = JSON.createObjectNode().put("id", id).put("name", name);
    if (explicit) {
      workflow.put("workflow_host", host);
    }
    workflow.set("steps", JSON.valueToTree(List.of(step("merge", host == null ? "generic-agent" : host,
        host != null, "endNode"))));
    request(base, token, "POST", OC + "/workflows", Map.of("psop", workflow), 201);
    ids.add(id);
    return id;
  }

  private static Map<String, Object> step(String name, String host, boolean local, String next) {
    return Map.of("name", name, "type", local ? "SelfLoop" : "AllSuccess",
        "subtasks", List.of(Map.of("agent", host, "skill", "merge", "description", "Summarize")),
        "next", List.of(Map.of("step", next, "condition", "")));
  }

  private JsonNode request(String base, String token, String method, String path, Object body, int expected)
      throws Exception {
    var httpRequest = HttpRequest.newBuilder(URI.create(base.replaceFirst("/+$", "") + path))
        .header("Authorization", "Bearer " + token).timeout(Duration.ofSeconds(20));
    if (body != null) {
      httpRequest.header("Content-Type", "application/json");
    }
    httpRequest.method(method, body == null ? HttpRequest.BodyPublishers.noBody()
        : HttpRequest.BodyPublishers.ofString(JSON.writeValueAsString(body)));
    var reply = http.send(httpRequest.build(), HttpResponse.BodyHandlers.ofString());
    assertEquals(expected, reply.statusCode(), method + " " + path);
    return JSON.readTree(reply.body());
  }
}
