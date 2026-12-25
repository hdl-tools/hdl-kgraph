library ieee; use ieee.std_logic_1164.all;
entity ff is port (ck, d : in std_logic; q : out std_logic); end;
architecture rtl of ff is signal qr : std_logic; begin
  process (ck) begin if rising_edge(ck) then qr <= d; end if; end process;
  q <= qr;
end;

library ieee; use ieee.std_logic_1164.all;
entity ge is
  generic (n : integer := 1);
  port (ck, d : in std_logic; q : out std_logic_vector(3 downto 0));
end;
architecture rtl of ge is begin
  g : for i in 0 to n - 1 generate
    f : entity work.ff port map (ck => ck, d => d, q => q(i));
  end generate;
end;
