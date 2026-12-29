// #826: unnamed branches of one generate if share a name (genblk1), and the
// taken one instantiates a vendor primitive slang does not know: neither is
// proof that a branch was not taken.
module ddr #(parameter TARGET = "ALTERA") (input clk);
  if (TARGET == "XILINX") begin
    IDDR p (.C(clk));
  end else if (TARGET == "ALTERA") begin
    altddio_in p (.inclock(clk));
  end
  if (TARGET == "NONE") begin : off
    ddr_leaf q (.clk(clk));
  end
endmodule
module ddr_leaf(input clk); endmodule
module ddr_top(input clk);
  ddr u (.clk(clk));
endmodule
