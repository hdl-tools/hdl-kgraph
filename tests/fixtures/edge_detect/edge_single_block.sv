// #253: a request synchronized by named flops that all sit in one always_ff,
// with the capture enable an edge detect (or a plain read) of the second
// stage. The logic comes after a complete two-flop synchronizer: req_q is
// n_flop/2, dat_q (captured under the enable) is a handshake.

// en = m2 & ~m3 (the issue's example).
module ed_and(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic m1, m2, m3, en;
  always_ff @(posedge clk_b) begin m1 <= req_q; m2 <= m1; m3 <= m2; end
  assign en = m2 & ~m3;
  always_ff @(posedge clk_b) if (en) q <= dat_q;
endmodule

// en = m2 ^ m3 (a toggle request).
module ed_xor(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic m1, m2, m3, en;
  always_ff @(posedge clk_b) begin m1 <= req_q; m2 <= m1; m3 <= m2; end
  assign en = m2 ^ m3;
  always_ff @(posedge clk_b) if (en) q <= dat_q;
endmodule

// en = m2 alone (m3 is a spare stage).
module ed_bare(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic m1, m2, m3, en;
  always_ff @(posedge clk_b) begin m1 <= req_q; m2 <= m1; m3 <= m2; end
  assign en = m2;
  always_ff @(posedge clk_b) if (en) q <= dat_q;
endmodule

// A registered edge detect: start_q <= m2 & ~m3.
module ed_reg(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic m1, m2, m3, start_q;
  always_ff @(posedge clk_b) begin m1 <= req_q; m2 <= m1; m3 <= m2; end
  always_ff @(posedge clk_b) start_q <= m2 & ~m3;
  always_ff @(posedge clk_b) if (start_q) q <= dat_q;
endmodule

// The edge detect and the capture in the stages' own process.
module ed_inblock(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic m1, m2, m3;
  always_ff @(posedge clk_b) begin
    m1 <= req_q; m2 <= m1; m3 <= m2;
    if (m2 & ~m3) q <= dat_q;
  end
endmodule

// Four stages, the edge detect on the third: n_flop/3.
module ed_three(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic m1, m2, m3, m4, en;
  always_ff @(posedge clk_b) begin m1 <= req_q; m2 <= m1; m3 <= m2; m4 <= m3; end
  assign en = m3 & ~m4;
  always_ff @(posedge clk_b) if (en) q <= dat_q;
endmodule

// The forms recognised before #253, for comparison: m3 in its own block ...
module ed_sep(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic m1, m2, m3, en;
  always_ff @(posedge clk_b) begin m1 <= req_q; m2 <= m1; end
  always_ff @(posedge clk_b) m3 <= m2;
  assign en = m2 & ~m3;
  always_ff @(posedge clk_b) if (en) q <= dat_q;
endmodule

module ed_sep_reg(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic m1, m2, m3, start_q;
  always_ff @(posedge clk_b) begin m1 <= req_q; m2 <= m1; end
  always_ff @(posedge clk_b) m3 <= m2;
  always_ff @(posedge clk_b) start_q <= m2 & ~m3;
  always_ff @(posedge clk_b) if (start_q) q <= dat_q;
endmodule

// ... and a shift vector.
module ed_vec(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic [2:0] s; logic en;
  always_ff @(posedge clk_b) s <= {s[1:0], req_q};
  assign en = s[1] & ~s[2];
  always_ff @(posedge clk_b) if (en) q <= dat_q;
endmodule

module ed_vec_reg(input logic clk_a, clk_b, r_i, input logic [7:0] d, output logic [7:0] q);
  logic req_q; logic [7:0] dat_q;
  always_ff @(posedge clk_a) req_q <= r_i;
  always_ff @(posedge clk_a) if (r_i) dat_q <= d;
  logic [2:0] s; logic start_q;
  always_ff @(posedge clk_b) s <= {s[1:0], req_q};
  always_ff @(posedge clk_b) start_q <= s[1] & ~s[2];
  always_ff @(posedge clk_b) if (start_q) q <= dat_q;
endmodule
