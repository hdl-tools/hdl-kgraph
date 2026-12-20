// #281: a bus port named bit by bit in an XDC (``get_ports sw[*]``).
module btop(input logic clk_a, input logic clk_b, input logic [1:0] sw, output logic [1:0] q);
  always_ff @(posedge clk_b) q <= sw;
endmodule
