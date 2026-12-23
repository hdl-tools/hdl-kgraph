// Names of a port declared in an inner scope are other objects (#450).
module scopes (clk, sel, q);
  parameter W = 1;
  input clk;
  input sel;
  output q;
  generate
    reg q;
    if (W > 1) begin : g
      reg [7:0] sel;
    end else begin
      wire [3:0] sel;
    end
  endgenerate
  genvar i;
  for (i = 0; i < 2; i = i + 1) begin : l
    wire [1:0] sel;
  end
  function f;
    input q;
    reg [5:0] sel;
    f = q;
  endfunction
  task t;
    input q;
    reg [6:0] sel;
    sel = q;
  endtask
  initial begin : b
    reg [8:0] sel;
    sel = 0;
  end
  always @(posedge clk) q <= sel;
endmodule

module other (q);
  input q;
  wire sel;
endmodule
