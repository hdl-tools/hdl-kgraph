// #540: a synchronizer whose data width is a parameter.
module sync #(parameter W = 1) (input logic cb, input logic [W-1:0] d, output logic [W-1:0] q);
  logic [W-1:0] s;
  always_ff @(posedge cb) begin
    s <= d;
    q <= s;
  end
endmodule
