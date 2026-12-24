// #548: the register, its readers and what joins them are in different modules.
module top(input logic ca, input logic cb, input logic [7:0] d, output logic [1:0] o);
  logic [7:0] bus;
  launch u_launch (.clk(ca), .d(d), .a_q(bus));
  mid u_mid (.clk(cb), .r(bus), .o(o));
endmodule
