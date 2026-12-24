// #483: the clocked process calls a package task of another file, so this file
// is parsed a second time, with the task's body. It tests BYPASS and does not
// define it: with it, a_q is also read without a synchronizer.
module tested(input logic clk_a, input logic clk_b, input logic d, output logic q, output logic r);
  logic a_q, s1, s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    sync_pkg::sync2(a_q, s1, s2);
    q <= s2;
  end
`ifdef BYPASS
  always_ff @(posedge clk_b) r <= a_q;
`endif
endmodule
