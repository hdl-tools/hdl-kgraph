// #212: a process with two real clocks has no single domain. It stays
// ambiguous, is skipped by the CDC analysis, and the report says so
// ("partial", ambiguous_process_count) instead of "complete".
module two_clock_process (
    input  logic clk_a,
    input  logic clk_b,
    input  logic d,
    output logic q,
    output logic r
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always @(posedge clk_a or posedge clk_b) q <= a_q;
  always_ff @(posedge clk_b) r <= a_q;
endmodule
