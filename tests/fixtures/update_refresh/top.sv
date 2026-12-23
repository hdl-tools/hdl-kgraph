`include "clk_def.svh"
// The launch flop has an edge on ``pre`` with no reset template, so its clock is
// a guess that the SDC create_clock upgrades, and ``update`` re-resolves it.
module cdc_dut(input logic clk_a, input logic clk_b, input logic pre, input logic rst_n,
               input logic d, output logic q);
  logic launch_q;
  always @(posedge clk_a or posedge pre) launch_q <= d;
  // the capture side
  always_ff @(posedge `CAP_CLK or negedge rst_n)
    if (!rst_n) q <= 1'b0;
    else q <= launch_q;
endmodule
