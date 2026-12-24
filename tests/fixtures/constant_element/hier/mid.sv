module mid(input logic clk, input logic [7:0] r, output logic [1:0] o);
  pick u_a (.clk(clk), .p(r), .o(o[0]));
  pick u_b (.clk(clk), .p(r), .o(o[1]));
endmodule
