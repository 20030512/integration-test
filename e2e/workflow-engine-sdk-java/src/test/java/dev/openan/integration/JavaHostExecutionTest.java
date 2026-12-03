
package dev.openan.integration;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import dev.openan.workflow.engine.client.A2ATExtension;
import dev.openan.workflow.engine.client.AgentCardJacksonModule;
import dev.openan.workflow.engine.control.ControlPoint;
import dev.openan.workflow.engine.control.EventCallback;
import dev.openan.workflow.engine.model.ExecutionResult;
import dev.openan.workflow.engine.model.MessageContent;
import dev.openan.workflow.engine.model.TaskResult;
import dev.openan.workflow.engine.model.Workflow;
import dev.openan.workflow.engine.registry.CenterExecutionReporting;
import dev.openan.workflow.engine.registry.HttpAuthProvider;
import dev.openan.workflow.engine.registry.LoadPsop;
import dev.openan.workflow.engine.registry.RegistryClient;
import dev.openan.workflow.engine.registry.TlsPolicy;
import dev.openan.workflow.engine.runner.ExecutePsop;
import dev.openan.workflow.engine.runner.ExecutionReporter;
import dev.openan.workflow.engine.runner.ExecutionReporter.DeliveryStatus;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.stream.Collectors;
import java.util.stream.StreamSupport;
import org.a2aproject.sdk.spec.AgentCard;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestReporter;
import org.junit.jupiter.api.io.TempDir;

class JavaHostExecutionTest {
  private static final String CENTER_PATH = "/rest/v1/orchestrate";
  private static final ObjectMapper JSON = new ObjectMapper().registerModule(new AgentCardJacksonModule());

  @TempDir Path scratch;

  @Test
  @DisplayName("DFX-workflow-engine-sdk-compatibility-001")
  @Tag("feature:workflow-engine-sdk-java")
  @Tag("environment:with-workload-cluster")
  @Tag("components:orchestration-center")
  @Tag("priority:P0")
  @Tag("execution:smoke")
  @Tag("milestone:26-winter")
  void should_report_equivalent_lifecycles_from_java_and_python() throws Exception {
    String python = setting("E2E_DFX_PYTHON");
    Gateway center = liveGateway();
    var auth = HttpAuthProvider.bearer(center.token);
    var tls = TlsPolicy.strict();
    String identity = "fit-compat-" + UUID.randomUUID();
    String host = "fit-compat-host";
    var steps = new ArrayList<Map<String, Object>>();
    for (String step : List.of("collect", "merge")) {
      steps.add(Map.of("name", step, "type", "SelfLoop",
          "subtasks", List.of(Map.of("agent", host, "skill", step, "description", step)),
          "next", List.of(Map.of("step", step.equals("collect") ? "merge" : "endNode", "condition", ""))));
    }
    var psop = Map.of("id", identity, "name", identity, "workflow_host", host, "steps", steps);
    center.json("POST", CENTER_PATH + "/workflows", Map.of("psop", psop), 201);
    var executionIds = new ArrayList<String>();
    Path pythonEvidence = scratch.resolve("python-run.json");
    Path pool = scratch.resolve("compat-spool");
    String spoolVariable = CenterExecutionReporting.SPOOL_VARIABLE;
    String instanceVariable = CenterExecutionReporting.INSTANCE_VARIABLE;
    String previousSpool = System.setProperty(spoolVariable, pool.toString());
    String previousInstance = System.setProperty(instanceVariable, host);
    try {
      var loaded = LoadPsop.loadForExecution(center.center, identity, auth, tls);
      assertTrue(loaded.workflow().getRevision().matches("[0-9a-f]{64}"));
      assertNotNull(loaded.reportingSource());
      Run javaRun;
      try (var reporting = new CenterExecutionReporting(center.center, auth, tls)) {
        var reporter = reporting.forPsop(loaded);
        assertNotNull(reporter);
        var control = ControlPoint.builder().onSelfTask(request ->
            CompletableFuture.completedFuture(TaskResult.success(List.of("result for " + request.getStepName()))))
            .build();
        javaRun = start(loaded.workflow(), List.of(), control, reporter, executionIds, null);
        assertTrue(javaRun.future.get(30, TimeUnit.SECONDS).isSuccess());
        assertEquals(DeliveryStatus.ACKNOWLEDGED, reporter.awaitDelivery(javaRun.id.get(), Duration.ofSeconds(20)));
      }
      assertEmptySpool(pool.resolve(host));

      Path pythonLog = scratch.resolve("python-sdk.log");
      var command = new ProcessBuilder(python, Path.of("fixtures/reporting_probe.py").toAbsolutePath().toString(),
          identity, pythonEvidence.toString()).redirectErrorStream(true).redirectOutput(pythonLog.toFile());
      command.environment().put(spoolVariable, pool.toString());
      command.environment().put(instanceVariable, host);
      var process = command.start();
      try {
        assertTrue(process.waitFor(50, TimeUnit.SECONDS), "Python SDK did not finish");
        assertEquals(0, process.exitValue(), () -> "Python SDK failed. See " + pythonLog);
      } finally {
        if (process.isAlive()) {
          process.destroyForcibly();
          process.waitFor(5, TimeUnit.SECONDS);
        }
        if (Files.isRegularFile(pythonEvidence)) {
          executionIds.add(JSON.readTree(pythonEvidence.toFile()).path("execution_id").asText());
        }
      }
      assertEmptySpool(pool.resolve(host));
      assertEquals(2, Set.copyOf(executionIds).size());
      var javaEvents = verifyReplayAndRedelivery(center, javaRun.id.get(), loaded.workflow().getRevision());
      var pythonEvents = verifyReplayAndRedelivery(center, executionIds.get(1), loaded.workflow().getRevision());
      assertEquals(javaEvents.get(0).path("source"), pythonEvents.get(0).path("source"));
      assertEquals(eventContract(javaEvents), eventContract(pythonEvents));
    } finally {
      restoreProperty(spoolVariable, previousSpool);
      restoreProperty(instanceVariable, previousInstance);
      removeFixture(center, identity, executionIds);
    }
  }

  private static void restoreProperty(String name, String previous) {
    if (previous == null) {
      System.clearProperty(name);
    } else {
      System.setProperty(name, previous);
    }
  }

  private static void assertEmptySpool(Path directory) throws IOException {
    assertTrue(Files.isDirectory(directory));
    try (var files = Files.walk(directory)) {
      assertFalse(files.anyMatch(path -> path.getFileName().toString().endsWith(".json")));
    }
  }

  private static List<JsonNode> verifyReplayAndRedelivery(Gateway center, String id, String revision)
      throws Exception {
    assertEquals(revision, assertTerminal(center, id, "success", "succeeded").path("psop_revision").asText());
    String path = CENTER_PATH + "/executions/" + id;
    var replay = center.request("GET", path + "/stream", null);
    assertEquals(200, replay.statusCode());
    var events = new ArrayList<JsonNode>();
    for (String line : replay.body().lines().filter(line -> line.startsWith("data:")).toList()) {
      events.add(JSON.readTree(line.substring(5)));
    }
    assertTrue(events.get(0).path("type").asText().endsWith(".execution.started.v1"));
    assertTrue(events.get(events.size() - 1).path("type").asText().endsWith(".execution.finished.v1"));
    var results = new ArrayList<String>();
    for (int index = 0; index < events.size(); index++) {
      var event = events.get(index);
      assertEquals(index + 1, event.path("seq").asInt());
      assertEquals("1.0", event.path("specversion").asText());
      assertEquals(events.get(0).path("subject"), event.path("subject"));
      if (event.path("type").asText().endsWith(".task.finished.v1")) {
        var data = event.path("data");
        assertEquals("succeeded", data.path("outcome").asText());
        results.add(data.path("task_ref").asText());
      }
    }
    assertEquals(List.of("s0/t0", "s1/t0"), results);
    var duplicate = center.observations(events);
    assertEquals(200, duplicate.statusCode());
    JsonNode acknowledgement = JSON.readTree(duplicate.body());
    assertEquals(0, acknowledgement.path("accepted").asInt());
    assertEquals(events.size(), acknowledgement.path("duplicates").asInt());
    var altered = events.get(0).<com.fasterxml.jackson.databind.node.ObjectNode>deepCopy();
    ((com.fasterxml.jackson.databind.node.ObjectNode) altered.path("data")).put("business_ref", "different reality");
    var conflict = center.observations(List.of(altered));
    assertEquals(409, conflict.statusCode());
    assertTrue(Set.of("EXECUTION_CLOSED", "EVENT_ID_CONFLICT", "SEQUENCE_OR_EVENT_ID_CONFLICT")
        .contains(JSON.readTree(conflict.body()).path("code").asText()));
    assertEquals(replay.body().lines().filter(line -> line.startsWith("data:")).toList(),
        center.request("GET", path + "/stream", null).body().lines().filter(line -> line.startsWith("data:")).toList());
    return events;
  }

  private static List<List<String>> eventContract(List<JsonNode> events) {
    return events.stream().map(event -> List.of(event.path("type").asText(),
        event.path("data").path("step_ref").asText(), event.path("data").path("task_ref").asText(),
        event.path("data").path("outcome").asText())).toList();
  }

  @Test
  @DisplayName("DFX-workflow-engine-sdk-compatibility-003")
  @Tag("feature:workflow-engine-sdk-java")
  @Tag("environment:docker-compose")
  @Tag("components:workflow-engine-sdk-python")
  @Tag("priority:P1")
  @Tag("execution:full")
  @Tag("milestone:26-winter")
  void should_preserve_the_documented_raw_history_contracts(TestReporter evidence) throws Exception {
    String python = setting("E2E_DFX_PYTHON");
    var workflows = new LinkedHashMap<String, Map<String, Object>>();
    workflows.put("successful", rawWorkflow("SelfLoop", List.of(Map.of("agent", "host", "skill", "success",
        "description", "Local operation")), "endNode"));
    workflows.put("failed", rawWorkflow("SelfLoop", List.of(Map.of("agent", "host", "skill", "fail",
        "description", "Refused operation")), "endNode"));
    workflows.put("invalid", rawWorkflow("SelfLoop", List.of(Map.of("agent", "host", "skill", "success",
        "description", "Invalid graph")), "missing-target"));
    var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
    ExecutorService threads = Executors.newCachedThreadPool();
    server.setExecutor(threads);
    String base = "http://127.0.0.1:" + server.getAddress().getPort();
    var slow = new Peer("slow", base + "/slow");
    var fast = new Peer("fast", base + "/fast");
    server.createContext("/slow/message:send", slow::handle);
    server.createContext("/fast/message:send", exchange -> {
      try {
        if (!slow.entered.await(5, TimeUnit.SECONDS)) {
          LifecycleWire.send(exchange, 504, new byte[0]);
        } else {
          fast.handle(exchange);
        }
      } catch (InterruptedException error) {
        Thread.currentThread().interrupt();
      } finally {
        exchange.close();
      }
    });
    var cards = List.of(fast.card, slow.card);
    workflows.put("cancelled", rawWorkflow("AnySuccess", List.of(
        Map.of("agent", "fast", "skill", "analysis-eval", "description", "Fast operation"),
        Map.of("agent", "slow", "skill", "analysis-eval", "description", "Pending operation")), "endNode"));
    server.start();
    try {
      CountDownLatch javaRelease = slow.hold();
      var javaRuns = new LinkedHashMap<String, JsonNode>();
      try {
        for (var run : workflows.entrySet()) {
          javaRuns.put(run.getKey(), captureJavaRun(run.getValue(), cards));
        }
      } finally {
        javaRelease.countDown();
      }
      assertEquals(1, slow.calls.get());
      assertEquals(1, fast.calls.get());
      CountDownLatch pythonRelease = slow.hold();
      Path input = scratch.resolve("raw-workflows.json");
      Path output = scratch.resolve("raw-python.json");
      Path log = scratch.resolve("raw-python.log");
      JSON.writeValue(input.toFile(), Map.of("workflows", workflows, "cards", List.of(fast.wireCard, slow.wireCard)));
      var process = new ProcessBuilder(python,
          Path.of("fixtures/raw_contract_probe.py").toAbsolutePath().toString(), input.toString(), output.toString())
          .redirectErrorStream(true).redirectOutput(log.toFile()).start();
      try {
        assertTrue(process.waitFor(40, TimeUnit.SECONDS), "Python raw contract probe did not finish");
        assertEquals(0, process.exitValue(), "Python raw contract probe failed:\n" + Files.readString(log));
      } finally {
        pythonRelease.countDown();
        if (process.isAlive()) {
          process.destroyForcibly();
          process.waitFor(5, TimeUnit.SECONDS);
        }
      }
      assertEquals(2, slow.calls.get());
      assertEquals(2, fast.calls.get());
      JsonNode pythonRuns = JSON.readTree(output.toFile());
      for (String run : workflows.keySet()) {
        JsonNode j = javaRuns.get(run);
        JsonNode p = pythonRuns.path(run);
        assertEquals(j.path("success"), p.path("success"), run);
        assertEquals(!Set.of("failed", "invalid").contains(run), j.path("success").asBoolean(), run);
        assertEquals(statuses(j.path("responses")), statuses(p.path("responses")), run);
        if (!run.equals("invalid")) {
          assertRawFields(j, "taskId", "errorCode", "errorDetails", true);
          assertRawFields(p, "task_id", "error_code", "error_details", false);
        }
      }
      assertEquals(List.of("cancelled", "success"), statuses(javaRuns.get("cancelled").path("responses")));
      for (JsonNode invalid : List.of(javaRuns.get("invalid"), pythonRuns.path("invalid"))) {
        assertTrue(invalid.path("error").asText().contains("missing-target"));
        assertTrue(invalid.path("history").isEmpty() && invalid.path("responses").isEmpty());
      }
      evidence.publishEntry("history", "Java taskId/errorCode/errorDetails; Python task_id/error_code/error_details");
      evidence.publishEntry("task_response", "Both expose status, and Java also exposes success");
      evidence.publishEntry("invalid DAG", "Java: " + javaRuns.get("invalid").path("error").asText()
          + " | Python: " + pythonRuns.path("invalid").path("error").asText());
    } finally {
      server.stop(0);
      threads.shutdownNow();
    }
  }

  private static Map<String, Object> rawWorkflow(String type, List<Map<String, String>> subtasks, String next) {
    return Map.of("name", "Raw compatibility fixture", "steps", List.of(Map.of("name", "task",
        "type", type, "subtasks", subtasks, "next", List.of(Map.of("step", next, "condition", "")))));
  }

  private static JsonNode captureJavaRun(Map<String, Object> workflow, List<AgentCard> cards) throws Exception {
    var responses = new ArrayList<Map<String, Object>>();
    var control = ControlPoint.builder().onTask(request -> taskTMessage())
        .onSelfTask(request -> CompletableFuture.completedFuture(request.getSkill().equals("fail")
            ? TaskResult.failure("fit.refused", "Fixture failed") : TaskResult.success(List.of("fixture completed"))))
        .build();
    var callback = new EventCallback() {
      @Override public synchronized void onEvent(String type, Map<String, Object> data) {
        if (type.equals("task_response")) {
          responses.add(data);
        }
      }
    };
    var result = ExecutePsop.builder().psop(Workflow.fromMap(workflow))
        .agentCards(cards).controlPoint(control).eventCallback(callback).execute().get(15, TimeUnit.SECONDS);
    return JSON.valueToTree(Map.of("success", result.isSuccess(), "error",
        result.getError() == null ? "" : result.getError(), "history", result.getHistory(), "responses", responses));
  }

  private static List<String> statuses(JsonNode events) {
    return StreamSupport.stream(events.spliterator(), false)
        .map(event -> event.path("status").asText()).sorted().toList();
  }

  private static void assertRawFields(JsonNode run, String task, String error, String details, boolean java) {
    for (String section : List.of("history", "responses")) {
      assertFalse(run.path(section).isEmpty());
      for (JsonNode row : run.path(section)) {
        assertTrue(row.has(task) && row.has(error) && row.has(details), row::toString);
        if (section.equals("responses")) {
          assertEquals(java, row.has("success"), row::toString);
        }
      }
    }
  }

  @Test
  @DisplayName("FIT-workflow-engine-sdk-java-host-execution-001")
  @Tag("feature:workflow-engine-sdk-java")
  @Tag("environment:with-workload-cluster")
  @Tag("components:orchestration-center")
  @Tag("components:registry-center")
  @Tag("components:mockagent")
  @Tag("priority:P0")
  @Tag("execution:smoke")
  @Tag("milestone:26-winter")
  void should_replay_node_result_when_java_host_runs_published_psop_once() throws Exception {
    String center = setting("ORCHESTRATION_CENTER_URL");
    Gateway gateway = new Gateway(center, setting("E2E_JAVA_OC_TOKEN"));
    var auth = HttpAuthProvider.bearer(gateway.token);
    var tls = TlsPolicy.strict();
    String agent = setting("E2E_JAVA_AGENT_NAME");
    String skill = setting("E2E_JAVA_AGENT_SKILL");
    String expectedReply = setting("E2E_JAVA_AGENT_REPLY");
    var registry = new RegistryClient(setting("REGISTRY_CENTER_URL"),
        HttpAuthProvider.bearer(setting("REGISTRY_ACCESS_TOKEN")), tls);
    var cardData = registry.fetchAgentCard(agent, setting("E2E_JAVA_AGENT_ORG"));
    assertNotNull(cardData, "the deterministic Task-T fixture must be published");
    AgentCard card = JSON.convertValue(cardData, AgentCard.class);
    assertEquals(agent, card.name());

    String id = "e2e-java-" + UUID.randomUUID();
    AtomicReference<String> executionId = new AtomicReference<>();
    var remoteCalls = new AtomicInteger();
    var localCalls = new AtomicInteger();
    gateway.create(id, agent, skill);
    try (var reporting = new CenterExecutionReporting(center, auth, tls, scratch)) {
      var loaded = LoadPsop.loadForExecution(center, id, auth, tls);
      assertEquals(id, loaded.workflow().getId());
      String revision = loaded.workflow().getRevision();
      assertTrue(revision != null && revision.matches("[0-9a-f]{64}"));
      assertNotNull(loaded.reportingSource());
      var reporter = reporting.forPsop(loaded);
      assertNotNull(reporter, "scope and source must allow reporting on the loaded PSOP");

      var controlPoint = ControlPoint.builder()
          .onTask(request -> {
            String extension = A2ATExtension.TASK_T.uri();
            var text = MessageContent.text("E2E Java node");
            return CompletableFuture.completedFuture(new MessageContent(
                text.parts(), Map.of(extension, "E2E Java node"), Set.of(extension)));
          })
          .onSelfTask(request -> {
            localCalls.incrementAndGet();
            return CompletableFuture.completedFuture(TaskResult.success(List.of("e2e aggregation")));
          }).build();
      var callback = new EventCallback() {
        @Override public void onEvent(String type, Map<String, Object> data) {
          if ("start".equals(type) && data.get("executionId") instanceof String value) {
            executionId.set(value);
          }
          if ("task_request".equals(type) && agent.equals(data.get("agent"))) {
            remoteCalls.incrementAndGet();
          }
        }
      };
      var running = ExecutePsop.builder().psop(loaded.workflow()).agentCards(List.of(card))
          .reporter(reporter).controlPoint(controlPoint).eventCallback(callback).execute();
      ExecutionResult result;
      try {
        result = running.get(60, TimeUnit.SECONDS);
      } finally {
        if (!running.isDone()) {
          running.cancel(true);
        }
      }
      assertTrue(result.isSuccess(), () -> String.valueOf(result.getError()));
      assertEquals(1, remoteCalls.get());
      assertEquals(1, localCalls.get());
      assertNotNull(executionId.get());
      assertEquals(DeliveryStatus.ACKNOWLEDGED,
          reporter.awaitDelivery(executionId.get(), Duration.ofSeconds(20)));

      JsonNode detail = gateway.json("GET", CENTER_PATH + "/execution-records/" + executionId.get(), null, 200).path("data");
      assertEquals(executionId.get(), detail.path("execution_id").asText());
      assertEquals(revision, detail.path("psop_revision").asText());
      assertEquals("success", detail.path("status").asText());
      JsonNode events = gateway.json("GET", CENTER_PATH + "/executions/" + executionId.get() + "/events", null, 200).path("events");
      List<String> terminalSummaries = new ArrayList<>();
      int successfulRemoteResults = 0;
      int executionFinished = 0;
      for (JsonNode row : events) {
        JsonNode event = row.path("event");
        JsonNode data = event.path("data");
        if (event.path("type").asText().endsWith(".task.finished.v1")) {
          String summary = data.path("result").path("summary").asText();
          terminalSummaries.add(summary);
          if (expectedReply.equals(summary)) {
            assertEquals("succeeded", data.path("outcome").asText());
            successfulRemoteResults++;
          }
        }
        if (event.path("type").asText().endsWith(".execution.finished.v1")) {
          assertEquals("succeeded", data.path("outcome").asText());
          executionFinished++;
        }
      }
      assertEquals(1, successfulRemoteResults,
          () -> "remote business reply must survive replay. Recorded summaries " + terminalSummaries);
      assertEquals(1, executionFinished);
    } finally {
      try {
        if (executionId.get() != null) {
          gateway.remove(CENTER_PATH + "/execution-records/" + executionId.get());
        }
      } finally {
        gateway.remove(CENTER_PATH + "/workflows/" + id);
      }
    }
  }


  @Test
  @DisplayName("FIT-workflow-engine-sdk-java-host-execution-002")
  @Tag("feature:workflow-engine-sdk-java")
  @Tag("environment:with-workload-cluster")
  @Tag("priority:P1")
  @Tag("execution:full")
  @Tag("milestone:26-winter")
  void reporting_recovers_without_changing_the_result_and_records_cancellation() throws Exception {
    Gateway gateway = liveGateway();
    String id = "e2e-java-lifecycle-" + UUID.randomUUID();
    var instances = new ArrayList<String>();
    try (var wire = new LifecycleWire(gateway.center)) {
      var peer = wire.peer("fit-lifecycle-peer");
      gateway.create(id, peer.name, "analysis-eval");
      try (var reporting = new CenterExecutionReporting(wire.address(), HttpAuthProvider.bearer(gateway.token),
          TlsPolicy.strict(), scratch)) {
        var loaded = LoadPsop.loadForExecution(gateway.center, id, HttpAuthProvider.bearer(gateway.token), TlsPolicy.strict());
        var reporter = reporting.forPsop(loaded);
        assertNotNull(reporter);
        var control = taskTControl(new AtomicInteger());
        var baseline = start(loaded.workflow(), List.of(peer.card), control, reporter, instances, null);
        ExecutionResult healthy = baseline.future().get(30, TimeUnit.SECONDS);
        assertTrue(healthy.isSuccess(), () -> healthy.getError() + ": " + healthy.getHistory());
        assertEquals(DeliveryStatus.ACKNOWLEDGED, reporter.awaitDelivery(baseline.id().get(), Duration.ofSeconds(20)));

        wire.ingestAvailable.set(false);
        var degraded = start(loaded.workflow(), List.of(peer.card), control, reporter, instances, null);
        ExecutionResult business = degraded.future().get(30, TimeUnit.SECONDS);
        assertTrue(business.isSuccess(), () -> String.valueOf(business.getError()));
        assertEquals(healthy.getStepOutputs(), business.getStepOutputs());
        assertEquals(2, peer.calls.get());
        assertTrue(wire.firstRejection.await(10, TimeUnit.SECONDS));
        assertEquals(404, gateway.request("GET", CENTER_PATH + "/execution-records/" + degraded.id().get(), null).statusCode());
        wire.ingestAvailable.set(true);
        assertEquals(DeliveryStatus.ACKNOWLEDGED, reporter.awaitDelivery(degraded.id().get(), Duration.ofSeconds(25)));
        assertTerminal(gateway, degraded.id().get(), "success", "succeeded");

        CountDownLatch gate = peer.hold();
        var cancelled = start(loaded.workflow(), List.of(peer.card), control, reporter, instances, null);
        try {
          assertTrue(peer.entered.await(10, TimeUnit.SECONDS));
          awaitRecord(gateway, cancelled.id().get());
          assertTrue(cancelled.future().cancel(true));
          assertTrue(cancelled.future().isCancelled());
          assertEquals(DeliveryStatus.ACKNOWLEDGED, reporter.awaitDelivery(cancelled.id().get(), Duration.ofSeconds(20)));
          assertTerminal(gateway, cancelled.id().get(), "stopped", "cancelled");
          assertEquals(3, peer.calls.get());
        } finally {
          gate.countDown();
          cancelled.future().cancel(true);
        }
      }
    } finally {
      removeFixture(gateway, id, instances);
    }
  }

  @Test
  @DisplayName("FIT-workflow-engine-sdk-java-host-execution-003")
  @Tag("feature:workflow-engine-sdk-java")
  @Tag("environment:with-workload-cluster")
  @Tag("priority:P1")
  @Tag("execution:full")
  @Tag("milestone:26-winter")
  void branches_overlap_and_the_local_join_consumes_each_result_once() throws Exception {
    Gateway gateway = liveGateway();
    String id = "e2e-java-join-" + UUID.randomUUID();
    var instances = new ArrayList<String>();
    try (var wire = new LifecycleWire(gateway.center)) {
      var first = wire.peer("fit-first-peer");
      var second = wire.peer("fit-second-peer");
      CountDownLatch firstGate = first.hold();
      CountDownLatch secondGate = second.hold();
      gateway.createParallel(id, List.of(first.name, second.name), "analysis-eval");
      var auth = HttpAuthProvider.bearer(gateway.token);
      var loaded = LoadPsop.loadForExecution(gateway.center, id, auth, TlsPolicy.strict());
      try (var reporting = new CenterExecutionReporting(gateway.center, auth, TlsPolicy.strict(), scratch)) {
        var reporter = reporting.forPsop(loaded);
        assertNotNull(reporter);
        var mergeCalls = new AtomicInteger();
        var context = new AtomicReference<Set<String>>();
        var secondFinished = new CountDownLatch(1);
        var control = ControlPoint.builder().onTask(request -> taskTMessage()).onSelfTask(request -> {
          mergeCalls.incrementAndGet();
          context.set(request.getWorkflowInput().upstreamResults().stream()
              .flatMap(step -> step.taskResults().stream())
              .flatMap(task -> task.outputs().stream())
              .map(Object::toString).collect(Collectors.toSet()));
          return CompletableFuture.completedFuture(TaskResult.success(List.of("joined")));
        }).build();
        var run = start(loaded.workflow(), List.of(first.card, second.card), control, reporter, instances, new EventCallback() {
          @Override
          public void onEvent(String type, Map<String, Object> data) {
            if ("task_response".equals(type) && second.name.equals(data.get("agent"))
                && Boolean.TRUE.equals(data.get("success"))) {
              secondFinished.countDown();
            }
          }
        });
        try {
          assertTrue(first.entered.await(10, TimeUnit.SECONDS));
          assertTrue(second.entered.await(10, TimeUnit.SECONDS));
          assertEquals(1, first.calls.get());
          assertEquals(1, second.calls.get());
          assertEquals(0, mergeCalls.get());
          secondGate.countDown();
          assertTrue(secondFinished.await(10, TimeUnit.SECONDS));
          assertFalse(run.future().isDone());
          assertEquals(0, mergeCalls.get());
          firstGate.countDown();
          ExecutionResult result = run.future().get(30, TimeUnit.SECONDS);
          assertTrue(result.isSuccess(), () -> String.valueOf(result.getError()));
          assertEquals(Set.of(first.reply(), second.reply()), context.get());
          assertEquals(1, mergeCalls.get());
          assertEquals(DeliveryStatus.ACKNOWLEDGED, reporter.awaitDelivery(run.id().get(), Duration.ofSeconds(20)));
          var detail = assertTerminal(gateway, run.id().get(), "success", "succeeded");
          assertEquals(loaded.workflow().getRevision(), detail.path("psop_revision").asText());
          var events = gateway.json("GET", CENTER_PATH + "/executions/" + run.id().get() + "/events", null, 200).path("events");
          for (var peer : List.of(first, second)) {
            long matches = StreamSupport.stream(events.spliterator(), false).map(row -> row.path("event"))
                .filter(event -> event.path("type").asText().endsWith(".task.finished.v1"))
                .filter(event -> peer.reply().equals(event.path("data").path("result").path("summary").asText()))
                .count();
            assertEquals(1, matches, "each remote artifact must be reportable");
          }
          assertEquals(1, first.calls.get());
          assertEquals(1, second.calls.get());
        } finally {
          firstGate.countDown();
          secondGate.countDown();
          run.future().cancel(true);
        }
      }
    } finally {
      removeFixture(gateway, id, instances);
    }
  }

  private static CompletableFuture<MessageContent> taskTMessage() {
    String extension = A2ATExtension.TASK_T.uri();
    String instruction = "E2E Java node";
    return CompletableFuture.completedFuture(
        new MessageContent(MessageContent.text(instruction).parts(), Map.of(extension, instruction), Set.of(extension)));
  }

  private static ControlPoint taskTControl(AtomicInteger aggregate) {
    return ControlPoint.builder().onTask(request -> taskTMessage())
        .onSelfTask(request -> {
          aggregate.incrementAndGet();
          return CompletableFuture.completedFuture(TaskResult.success(List.of("joined")));
        }).build();
  }

  private record Run(AtomicReference<String> id, CompletableFuture<ExecutionResult> future) {}

  private static Run start(Workflow workflow, List<AgentCard> cards, ControlPoint control,
      ExecutionReporter reporter, List<String> executions, EventCallback delegate) {
    var id = new AtomicReference<String>();
    var callback = new EventCallback() {
      @Override public void onEvent(String type, Map<String, Object> data) {
        if ("start".equals(type) && data.get("executionId") instanceof String value) {
          id.set(value);
          synchronized (executions) {
            executions.add(value);
          }
        }
        if (delegate != null) delegate.onEvent(type, data);
      }
    };
    return new Run(id, ExecutePsop.builder().psop(workflow).agentCards(cards)
        .reporter(reporter).controlPoint(control).eventCallback(callback).execute());
  }

  private static Gateway liveGateway() {
    return new Gateway(setting("ORCHESTRATION_CENTER_URL"), setting("E2E_JAVA_OC_TOKEN"));
  }

  private static void removeFixture(Gateway gateway, String workflowId, List<String> executions) throws Exception {
    try {
      synchronized (executions) {
        for (String id : executions) gateway.remove(CENTER_PATH + "/execution-records/" + id);
      }
    } finally {
      gateway.remove(CENTER_PATH + "/workflows/" + workflowId);
    }
  }

  private static void awaitRecord(Gateway gateway, String identity) throws Exception {
    assertNotNull(identity);
    long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(10);
    String record = CENTER_PATH + "/execution-records/" + identity;
    while (System.nanoTime() < deadline) {
      if (gateway.request("GET", record, null).statusCode() == 200) return;
      Thread.sleep(80);
    }
    assertEquals(200, gateway.request("GET", record, null).statusCode(), "started execution not persisted");
  }

  private static JsonNode assertTerminal(Gateway gateway, String id, String status, String outcome) throws Exception {
    JsonNode detail = gateway.json("GET", CENTER_PATH + "/execution-records/" + id, null, 200).path("data");
    assertEquals(id, detail.path("execution_id").asText());
    assertEquals(status, detail.path("status").asText());
    JsonNode events = gateway.json("GET", CENTER_PATH + "/executions/" + id + "/events", null, 200).path("events");
    var finals = StreamSupport.stream(events.spliterator(), false).map(row -> row.path("event"))
        .filter(event -> event.path("type").asText().endsWith(".execution.finished.v1")).toList();
    assertEquals(1, finals.size());
    assertEquals(outcome, finals.get(0).path("data").path("outcome").asText());
    return detail;
  }

  private static String setting(String name) {
    String value = System.getenv(name);
    assumeTrue(value != null && !value.isBlank(), "Set " + name + " for the Java E2E deployment");
    return value;
  }

  private static final class LifecycleWire implements AutoCloseable {
    final AtomicBoolean ingestAvailable = new AtomicBoolean(true);
    final CountDownLatch firstRejection = new CountDownLatch(1);
    private final HttpServer server;
    private final ExecutorService executor = Executors.newCachedThreadPool();

    LifecycleWire(String upstream) throws IOException {
      server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
      server.setExecutor(executor);
      var forwardingClient = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
      server.createContext("/api/v1/execution-events", exchange -> {
        try {
          byte[] body = exchange.getRequestBody().readAllBytes();
          if (!ingestAvailable.get()) {
            firstRejection.countDown();
            send(exchange, 503, new byte[0]);
            return;
          }
          var request = HttpRequest.newBuilder(URI.create(upstream + "/api/v1/execution-events"))
              .timeout(Duration.ofSeconds(10)).POST(HttpRequest.BodyPublishers.ofByteArray(body));
          for (String name : List.of("Authorization", "Content-Type")) {
            var content = exchange.getRequestHeaders().getFirst(name);
            if (content != null) request.header(name, content);
          }
          var response = forwardingClient.send(request.build(), HttpResponse.BodyHandlers.ofByteArray());
          send(exchange, response.statusCode(), response.body());
        } catch (InterruptedException error) {
          Thread.currentThread().interrupt();
          send(exchange, 503, new byte[0]);
        } finally {
          exchange.close();
        }
      });
      server.start();
    }

    String address() {
      return "http://127.0.0.1:" + server.getAddress().getPort();
    }

    Peer peer(String name) {
      var peer = new Peer(name, address() + "/" + name);
      server.createContext("/" + name + "/message:send", peer::handle);
      return peer;
    }

    private static void send(HttpExchange exchange, int status, byte[] body) throws IOException {
      exchange.getResponseHeaders().set("Content-Type", "application/json");
      exchange.sendResponseHeaders(status, body.length == 0 ? -1 : body.length);
      if (body.length != 0) exchange.getResponseBody().write(body);
    }

    @Override
    public void close() {
      server.stop(0);
      executor.shutdownNow();
    }
  }

  private static final class Peer {
    final String name;
    final Map<String, Object> wireCard;
    final AgentCard card;
    final AtomicInteger calls = new AtomicInteger();
    volatile CountDownLatch entered = new CountDownLatch(0);
    private volatile CountDownLatch release = new CountDownLatch(0);

    Peer(String name, String url) {
      this.name = name;
      String extension = A2ATExtension.TASK_T.uri();
      wireCard = Map.of(
          "name", name, "description", "Task-T integration peer", "version", "1.0.0",
          "defaultInputModes", List.of("text"), "defaultOutputModes", List.of("text"),
          "capabilities", Map.of("extensions", List.of(Map.of("uri", extension, "required", true))),
          "skills", List.of(Map.of("id", "analysis-eval", "name", "Analysis and Evaluation",
              "description", "FIT task", "tags", List.of("fit"))),
          "supportedInterfaces", List.of(Map.of("protocolBinding", "HTTP+JSON", "protocolVersion", "1.0.0", "url", url)));
      card = JSON.convertValue(wireCard, AgentCard.class);
    }

    CountDownLatch hold() {
      release = new CountDownLatch(1);
      entered = new CountDownLatch(1);
      return release;
    }

    String reply() {
      return name + " artifact";
    }

    void handle(HttpExchange exchange) throws IOException {
      try {
        var request = JSON.readTree(exchange.getRequestBody());
        var message = request.path("message");
        if (!"POST".equals(exchange.getRequestMethod()) ||
            message.path("metadata").path(A2ATExtension.TASK_T.uri()).isMissingNode()) {
          LifecycleWire.send(exchange, 422, "{\"message\":\"Task-T metadata required\"}".getBytes(StandardCharsets.UTF_8));
          return;
        }
        calls.incrementAndGet();
        var gate = release;
        entered.countDown();
        if (!gate.await(30, TimeUnit.SECONDS)) {
          LifecycleWire.send(exchange, 504, new byte[0]);
          return;
        }
        String taskId = UUID.randomUUID().toString();
        var task = Map.of("id", taskId, "contextId", message.path("contextId").asText(),
            "status", Map.of("state", "TASK_STATE_COMPLETED"),
            "artifacts", List.of(Map.of("artifactId", taskId + "-artifact",
                "parts", List.of(Map.of("text", reply())))));
        LifecycleWire.send(exchange, 200, JSON.writeValueAsBytes(Map.of("task", task)));
      } catch (InterruptedException error) {
        Thread.currentThread().interrupt();
      } finally {
        exchange.close();
      }
    }
  }

  private static final class Gateway {
    private final String center;
    private final String token;
    private final HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(10)).build();

    Gateway(String center, String token) {
      this.center = center.replaceFirst("/+$", "");
      this.token = token;
    }

    void create(String id, String agent, String skill) throws Exception {
      createParallel(id, List.of(agent), skill);
    }

    void createParallel(String id, List<String> agents, String skill) throws Exception {
      List<String> branches = agents.stream().map(agent -> "step_" + agent).toList();
      List<Map<String, Object>> steps = new ArrayList<>();
      for (int index = 0; index < agents.size(); index++) {
        steps.add(Map.of("name", branches.get(index),
            "subtasks", List.of(Map.of("agent", agents.get(index), "skill", skill, "description", "remote fixture")),
            "next", List.of(Map.of("step", "merge", "condition", ""))));
      }
      Map<String, Object> local = Map.of("name", "merge", "type", "SelfLoop",
          "context_from", branches,
          "subtasks", List.of(Map.of("agent", "java-e2e-host", "skill", "merge", "description", "local aggregation")),
          "next", List.of(Map.of("step", "endNode", "condition", "")));
      steps.add(local);
      var workflow = Map.of("id", id, "name", id, "workflow_host", "java-e2e-host",
          "steps", steps);
      assertEquals(id, json("POST", CENTER_PATH + "/workflows", Map.of("psop", workflow), 201)
          .path("data").path("workflow_id").asText());
    }

    JsonNode json(String method, String path, Object body, int expected) throws Exception {
      var response = request(method, path, body);
      assertEquals(expected, response.statusCode(), method + " " + path);
      return JSON.readTree(response.body());
    }

    void remove(String path) throws Exception {
      int status = request("DELETE", path, null).statusCode();
      assertTrue(status == 200 || status == 404, "DELETE " + path + " HTTP " + status);
      assertEquals(404, request("GET", path, null).statusCode(), path);
    }

    private HttpResponse<String> request(String method, String path, Object body) throws Exception {
      return request(method, path, body, "application/json");
    }

    HttpResponse<String> observations(List<JsonNode> events) throws Exception {
      return request("POST", "/api/v1/execution-events", events, "application/cloudevents-batch+json");
    }

    private HttpResponse<String> request(String method, String path, Object body, String contentType) throws Exception {
      var request = HttpRequest.newBuilder(URI.create(center + path)).timeout(Duration.ofSeconds(30))
          .header("Authorization", "Bearer " + token);
      if (body == null) {
        request.method(method, HttpRequest.BodyPublishers.noBody());
      } else {
        request.header("Content-Type", contentType)
            .method(method, HttpRequest.BodyPublishers.ofString(JSON.writeValueAsString(body)));
      }
      return client.send(request.build(), HttpResponse.BodyHandlers.ofString());
    }
  }
}
