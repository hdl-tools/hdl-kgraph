// #570: synchronizers of one bit, one and two levels deep.
module sync1 (input logic clk, input logic d, output logic q);
  logic meta;
  always_ff @(posedge clk) begin
    meta <= d;
    q <= meta;
  end
endmodule

module sync1_wrap (input logic clk, input logic d, output logic q);
  sync1 u_sync (.clk, .d, .q);
endmodule
