// #510: tasks of the package in pkg.sv, so another file's.

module pkg_written (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  import tasks_pkg::*;
  always_ff @(posedge clk_a) written(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module pkg_inherits (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  import tasks_pkg::*;
  always_ff @(posedge clk_a) tasks_pkg::inherits(d, y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module pkg_inherits_named (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  import tasks_pkg::*;
  always_ff @(posedge clk_a) inherits(.x(d), .y1(y), .q1(a_q));
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module pkg_plain (
    input logic clk_a, input logic clk_b, input logic d, output logic r
);
  logic a_q, y;
  import tasks_pkg::*;
  always_ff @(posedge clk_a) plain(
`ifdef DBG
      1'b0,
`else
      d,
`endif
      y, a_q);
  always_ff @(posedge clk_b) r <= a_q;
endmodule

module pkg_sync (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q, s1;
  import tasks_pkg::*;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) sync2(a_q, s1, q);
endmodule
