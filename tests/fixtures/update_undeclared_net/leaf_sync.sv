module leaf(input logic clk, input logic d, input logic en, output logic q);
  logic s;
  always_ff @(posedge clk) begin
    s <= d;
    q <= s;
  end
endmodule
