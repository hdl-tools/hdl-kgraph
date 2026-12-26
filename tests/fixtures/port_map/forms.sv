// The forms a port, a parameter and a connection can have (#182).
interface bus_if(input logic clk);
  modport slave(input clk);
endinterface

module forms #(
    parameter int W = 8,
    parameter type T = logic [3:0],
    parameter X
) (
    input logic clk,
    output logic [W-1:0] y, z,
    bus_if.slave bus,
    input T t,
    output logic mem [0:3]
`ifdef FPGA
    , input logic only_fpga
`endif
);
  localparam DEEP = W + 1;
endmodule

module plain(a, b);
  input [3:0] a;
  output reg b;
endmodule

module top;
  logic clk;
  logic [7:0] y;
  forms u_named(.clk(clk), .y(y), .z(), .nope(clk));
  forms u_wild(.y(y), .*);
  plain u_pos(4'd1, );
endmodule
