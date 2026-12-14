// @vitest-environment node

import { NextRequest } from "next/server";
import { afterEach, expect, it, vi } from "vitest";
import { logger } from "@/lib/utils/logger";

vi.mock("@/lib/utils/logger", () => ({
    logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.useRealTimers();
});

it("correlates feedback across the proxy and records early rejections without input data", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    vi.stubEnv("AUTH_API_URL", "https://backend.test");
    const privateValue = "private@example.org";
    const upstream = vi.fn<typeof fetch>().mockResolvedValue(
        Response.json({ detail: [{ input: privateValue }] }, { status: 422 }),
    );
    vi.stubGlobal("fetch", upstream);
    const { POST } = await import("../route");
    const params = { params: Promise.resolve({ path: ["feedback"] }) };
    const post = (body: object) => POST(new NextRequest("https://site.test/api/auth/feedback", {
        method: "POST",
        headers: {
            origin: "https://site.test",
            "x-real-ip": "192.0.2.10",
            "x-request-id": privateValue,
        },
        body: JSON.stringify(body),
    }), params);

    const proxied = await post({ message: "Тестовое сообщение", form_token: "a".repeat(43) });
    const requestId = new Headers(upstream.mock.calls[0][1]?.headers).get("x-request-id");
    expect(requestId).toMatch(/^[a-f0-9-]{36}$/);
    expect(proxied.headers.get("x-request-id")).toBe(requestId);
    expect(logger.warn).toHaveBeenCalledWith("Auth proxy error response", {
        requestId, path: "/api/auth/feedback", method: "POST", status: 422,
    });

    for (let attempt = 0; attempt < 4; attempt++) {
        expect((await post({ reply_email: privateValue })).status).toBe(422);
    }
    expect(logger.warn).toHaveBeenCalledWith("feedback.submission_rejected", expect.objectContaining({
        layer: "frontend", reason: "validation", status: 422,
    }));

    expect((await post({ reply_email: privateValue })).status).toBe(429);
    expect(logger.warn).toHaveBeenCalledWith("feedback.rate_limited", expect.objectContaining({
        layer: "frontend", stage: "submission", status: 429,
    }));
    expect(upstream).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(vi.mocked(logger.warn).mock.calls)).not.toContain(privateValue);
});
