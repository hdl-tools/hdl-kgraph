// #253 negatives: logic before the second stage, or no synchronizer at all,
// stays unsynchronized when the stages share one always_ff.

// en = m1 & ~m2: the first stage feeds logic.
module en_first(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic m1, m2, m3, en;
  always_ff @(posedge clk_b) begin m1 <= req_q; m2 <= m1; m3 <= m2; end
  assign en = m1 & ~m2;
  always_ff @(posedge clk_b) if (en) q <= dat_q;
endmodule

// Two stages in one block, the edge detect on the first.
module en_two(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic m1, m2, en;
  always_ff @(posedge clk_b) begin m1 <= req_q; m2 <= m1; end
  assign en = m1 & ~m2;
  always_ff @(posedge clk_b) if (en) q <= dat_q;
endmodule

// en = req_q: the raw request.
module en_raw(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic m1, m2, m3, en;
  always_ff @(posedge clk_b) begin m1 <= req_q; m2 <= m1; m3 <= m2; end
  assign en = req_q;
  always_ff @(posedge clk_b) if (en) q <= dat_q;
endmodule
