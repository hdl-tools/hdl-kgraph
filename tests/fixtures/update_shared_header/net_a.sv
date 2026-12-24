// Two headers in a clean file: a process of one reads a net of the other, which
// this file includes too.
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  `include "net_drv.svh"
endmodule
