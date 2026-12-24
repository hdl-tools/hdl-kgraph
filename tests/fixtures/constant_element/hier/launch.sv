module launch(input logic clk, input logic [7:0] d, output logic [7:0] a_q);
  always_ff @(posedge clk) a_q <= d;
endmodule
